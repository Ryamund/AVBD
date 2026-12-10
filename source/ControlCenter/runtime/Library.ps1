function Assert-PublishedFile([string]$Path) {
    if ([string]::IsNullOrWhiteSpace($Path) -or ![IO.Path]::IsPathFullyQualified($Path)) {
        Fail '[LIBRARY] 请提供已发布文件在正式媒体库内的绝对路径。'
    }
    $path = [IO.Path]::GetFullPath($Path)
    $root = [IO.Path]::GetFullPath($settings.libraryRoot).TrimEnd('\')
    if (!$path.StartsWith($root+'\',[StringComparison]::OrdinalIgnoreCase)) {
        Fail '[LIBRARY] 只接受正式媒体库内的已发布文件。'
    }
    $node = Get-Item -LiteralPath $path -ErrorAction SilentlyContinue
    if (!$node -or $node.PSIsContainer -or $node.Length -le 0) { Fail '[LIBRARY] 发布文件缺失或大小为零。' }
    while ($node) {
        if ($node.Attributes -band [IO.FileAttributes]::ReparsePoint) { Fail '[LIBRARY] 发布路径包含重解析点。' }
        if ($node.FullName -eq $root) { break }
        $node = if ($node.PSIsContainer) { $node.Parent } else { $node.Directory }
    }
    return $path
}

function Get-RefreshState {
    $queue = Read-State $stateFile
    if ($queue) { return $queue }
    return @{ library_refresh_pending=$false; entries=@(); error=$null }
}

function Add-LibraryRefresh([string]$Video, [string[]]$Tracks, [string]$Group, [bool]$Defer = $false,
    [string]$ExpectedTitle = '', [string]$ExpectedPoster = '', [string]$IntakeKey = '') {
    $safeVideo = Assert-PublishedFile $Video
    if ([IO.Path]::GetExtension($safeVideo) -notin @('.mp4','.mkv','.avi','.mov','.m4v','.webm','.ts','.m2ts','.wmv')) {
        Fail '[LIBRARY] 只接受项目正式库中的真实视频格式。'
    }
    if ($Group -and $Group -notmatch '^[A-Za-z0-9-]{1,64}$') { Fail '[LIBRARY] 媒体库 ID 无效。' }
    $group = if ($Group) { $Group } else { 'AVBD 影片库' }
    $subtitlePrefix = Join-Path ([IO.Path]::GetDirectoryName($safeVideo)) ([IO.Path]::GetFileNameWithoutExtension($safeVideo) + '.')
    $safeTracks = @($Tracks | ForEach-Object {
        $track = Assert-PublishedFile $_
        if (!$track.StartsWith($subtitlePrefix,[StringComparison]::OrdinalIgnoreCase) -or
            [IO.Path]::GetDirectoryName($track) -ne [IO.Path]::GetDirectoryName($safeVideo) -or
            [IO.Path]::GetExtension($track) -notin @('.srt','.ass','.ssa','.vtt','.sub')) {
            Fail '[LIBRARY] 字幕须与视频同目录且文件名基于该视频名称。'
        }
        $track
    } | Sort-Object -Unique)
    $lock = Enter-ProjectLock 'library' 5
    try {
        $queue = Get-RefreshState
        $existing = @($queue.entries | Where-Object path -eq $safeVideo)
        $trackSet = @(($existing.subtitles + $safeTracks) | Where-Object {$_} | Sort-Object -Unique)
        $entry = @{ id=[Guid]::NewGuid().ToString('N'); path=$safeVideo; subtitles=$trackSet;
            library=$group; queuedUtc=[DateTimeOffset]::UtcNow.ToString('o') }
        if ($ExpectedTitle) { $entry.expectedTitle = $ExpectedTitle }
        elseif ($existing.Count -and $existing[0].expectedTitle) { $entry.expectedTitle = $existing[0].expectedTitle }
        if ($ExpectedPoster) { $entry.expectedPoster = Assert-PublishedFile $ExpectedPoster }
        elseif ($existing.Count -and $existing[0].expectedPoster) { $entry.expectedPoster = $existing[0].expectedPoster }
        if ($IntakeKey) { $entry.intakeKey = $IntakeKey }
        elseif ($existing.Count -and $existing[0].intakeKey) { $entry.intakeKey = $existing[0].intakeKey }
        $old = $existing | Select-Object -First 1
        if (!$entry.intakeKey -or !$old -or $old.library -ne $entry.library -or $old.expectedTitle -cne $entry.expectedTitle -or
            $old.expectedPoster -ne $entry.expectedPoster -or $old.intakeKey -ne $entry.intakeKey -or
            @($old.subtitles).Count -ne $trackSet.Count -or @($trackSet | Where-Object { $_ -notin $old.subtitles }).Count) {
            $queue.entries = @($queue.entries | Where-Object path -ne $safeVideo) + @($entry)
            $queue.library_refresh_pending = $true
            Save-State $stateFile $queue
        }
    } finally { $lock.Dispose() }
    Write-Log 'Library' '已登记完整发布，等待 Emby 验证实际入库。'
    if (!$Defer -and (Get-EmbyIdentity) -eq $settings.embyServerId) {
        try { return Invoke-LibraryRefresh } catch {
            Write-Log 'Library' "实时刷新稍后重试。$(Get-SafeError $_)"
        }
    }
    return @{ library_refresh_pending=$true; queued=1; method='persistent queue' }
}

function Confirm-LibraryEntries($Entries) {
    $probeFile = Join-Path $stateRoot ('verify-' + [Guid]::NewGuid().ToString('N') + '.json')
    try {
        Save-State $probeFile @($Entries)
        $python = (Get-Command python.exe -ErrorAction Stop).Source
        $reply = Invoke-Native $python @((Join-Path $script:runtimeRoot 'verify_emby_library.py'),
            (Join-Path $settings.embyData 'data\library.db'),$probeFile) 8
        return $reply | ConvertFrom-Json
    } finally { if ([IO.File]::Exists($probeFile)) { [IO.File]::Delete($probeFile) } }
}

function Confirm-OrganizedTitle($Entry, $ItemId) {
    if (!$Entry.expectedTitle) { return $true }
    if ($ItemId -notmatch '^\d+$') { return $false }
    $url = "/Items?Ids=$ItemId&Fields=Path,LockData,LockedFields"
    $film = ((Request-Emby $url).Content | ConvertFrom-Json).Items | Select-Object -First 1
    if (!$film -or $film.Path -ne $Entry.path) { return $false }
    if ($Entry.expectedPoster) {
        $images = (Request-Emby "/Items/$ItemId/Images").Content | ConvertFrom-Json
        if ($film.Name -ceq $Entry.expectedTitle -and @($images | Where-Object {
            $_.ImageType -eq 'Primary' -and $_.Path -eq $Entry.expectedPoster
        }).Count -eq 1) { return $true }
        if ($film.LockData -or $film.LockedFields -contains 'Name' -or $film.LockedFields -contains 'Images' -or
            ($film.Name -cne $Entry.expectedTitle -and $film.Name -cne [IO.Path]::GetFileNameWithoutExtension($Entry.path))) {
            return $false
        }
        $reply = Request-Emby "/Items/$ItemId/Refresh?Recursive=false&MetadataRefreshMode=FullRefresh&ImageRefreshMode=FullRefresh&ReplaceAllMetadata=true&ReplaceAllImages=true" 'POST'
        if ($reply.StatusCode -notin 200,204) { return $false }
        for ($i=0; $i -lt 8; $i++) {
            Start-Sleep -Milliseconds 750
            $film = ((Request-Emby $url).Content | ConvertFrom-Json).Items | Select-Object -First 1
            $images = (Request-Emby "/Items/$ItemId/Images").Content | ConvertFrom-Json
            if ($film.Path -eq $Entry.path -and $film.Name -ceq $Entry.expectedTitle -and @($images | Where-Object {
                $_.ImageType -eq 'Primary' -and $_.Path -eq $Entry.expectedPoster
            }).Count -eq 1) { return $true }
        }
        return $false
    }
    if ($film.Name -ceq $Entry.expectedTitle) { return $true }
    if ($film.LockData -or $film.LockedFields -contains 'Name' -or
        $film.Name -cne [IO.Path]::GetFileNameWithoutExtension($Entry.path)) {
        Write-Log 'Library' "保留条目 $ItemId 已有的自定义标题或锁定设置。"
        return $true
    }
    $reply = Request-Emby "/Items/$ItemId/Refresh?Recursive=false&MetadataRefreshMode=FullRefresh&ImageRefreshMode=ValidationOnly&ReplaceAllMetadata=true&ReplaceAllImages=false" 'POST'
    if ($reply.StatusCode -notin 200,204) { return $false }
    for ($i=0; $i -lt 8; $i++) {
        Start-Sleep -Milliseconds 750
        $film = ((Request-Emby $url).Content | ConvertFrom-Json).Items | Select-Object -First 1
        if ($film.Path -eq $Entry.path -and $film.Name -ceq $Entry.expectedTitle) { return $true }
    }
    return $false
}

function Notify-LibraryMonitor($Entries) {
    foreach ($entry in $Entries) {
        # A generated NFO can be safely touched, without rewriting the movie or subtitle.
        $nfo = [IO.Path]::ChangeExtension($entry.path,'.nfo')
        if (![IO.File]::Exists($nfo)) { continue }
        $nfo = Assert-PublishedFile $nfo
        [IO.File]::SetLastWriteTimeUtc($nfo,[DateTime]::UtcNow)
    }
}

function Get-MonitorWaitSeconds {
    $config = Join-Path $settings.embyData 'config\system.xml'
    $delay = 90
    try {
        $doc = [Xml.XmlDocument]::new()
        $doc.Load($config)
        $value = $doc.DocumentElement.SelectSingleNode('LibraryMonitorDelaySeconds').InnerText
        $parsed = 0
        if ([int]::TryParse($value,[ref]$parsed)) { $delay = $parsed }
    } catch {}
    return [Math]::Clamp($delay + 30, 45, 150)
}

function Invoke-LibraryRefresh([scriptblock]$ShouldStop) {
    $job = Enter-ProjectLock 'refresh-worker' 1
    try {
        $batch = Get-RefreshState
        if (!$batch.library_refresh_pending -or !$batch.entries.Count) {
            return @{ library_refresh_pending=$false; confirmed=0 }
        }
        if ((Get-EmbyIdentity) -ne $settings.embyServerId) {
            return @{ library_refresh_pending=$true; confirmed=0; reason='Emby 未运行或未通过身份验证' }
        }
        $accepted = @()
        $blocked = 0
        $needed = @(foreach ($entry in $batch.entries) {
            try {
                [void](Assert-PublishedFile $entry.path)
                foreach ($subtitle in $entry.subtitles) { [void](Assert-PublishedFile $subtitle) }
                $entry
            } catch {
                $blocked++
                Write-Log 'Library' "待刷新记录暂不可核验，继续检查本批其他记录。$(Get-SafeError $_)"
            }
        })
        $route = 'none'
        $errorText = $null
        if ($needed.Count) {
            $route = 'native file monitor'
            $indexed = @(Confirm-LibraryEntries $needed)
            $accepted = $indexed
            $notifications = @($needed | Where-Object {
                $_.id -notin $indexed.entry -or !$_.intakeKey -or $_.subtitles.Count
            })
            $request = @{ Updates=@($notifications | ForEach-Object {
                @{ Path=$_.path; UpdateType=$(if ($_.id -in $indexed.entry) { 'Modified' } else { 'Created' }) }
            }) }
            if (!$notifications.Count) { $route = 'already indexed' }
            else {
            try {
                $requestUtc=[DateTimeOffset]::UtcNow.ToString('o')
                $reply = Request-Emby '/Library/Media/Updated' 'POST' $request
                if ($reply.StatusCode -in @(200,204)) { $route='Emby directed API' }
                elseif ($reply.StatusCode -in @(401,403)) {
                    $errorText = "定向刷新 HTTP $($reply.StatusCode)，已核对原生文件监控。"
                } else {
                    $errorText = "定向刷新 HTTP $($reply.StatusCode)，本批次保留以重试。"
                    $route = 'failed'
                }
            } catch {
                $route = 'failed'
                $errorText = 'Emby 定向刷新请求未成功，本批次保留以重试。'
            }
            }
        }
        if ($route -in @('native file monitor','Emby directed API')) {
            $accepted = @(Confirm-LibraryEntries $needed)
            $scanState = Read-State (Join-Path $stateRoot 'folder-scan.json')
            $canScan = !$scanState.nextUtc -or [DateTimeOffset]::UtcNow -ge [DateTimeOffset]::Parse($scanState.nextUtc)
            if ($route -eq 'Emby directed API' -and $canScan -and $accepted.Count -lt $needed.Count) {
                # A file added under a previously unknown directory may need a folder scan.
                try {
                    $folders = (Request-Emby '/Library/VirtualFolders').Content | ConvertFrom-Json
                    $match = @($folders | Where-Object { @($_.Locations).Count -eq 1 -and $_.Locations[0] -eq $settings.libraryRoot })
                    if ($match.Count -eq 1 -and $match[0].ItemId -match '^\d+$') {
                        $id=$match[0].ItemId
                        $scan=Request-Emby "/Items/$id/Refresh?Recursive=true&MetadataRefreshMode=ValidationOnly&ImageRefreshMode=ValidationOnly&ReplaceAllMetadata=false&ReplaceAllImages=false" 'POST'
                        if($scan.StatusCode -notin 200,204){$errorText="片库补扫 HTTP $($scan.StatusCode)。"}
                        else {Save-State (Join-Path $stateRoot 'folder-scan.json') @{nextUtc=[DateTimeOffset]::UtcNow.AddSeconds(30).ToString('o')}}
                    }
                } catch { $errorText='定向片库补扫暂不可用，保留原文件监控核验。' }
            }
            if ($route -eq 'native file monitor' -and $accepted.Count -lt $needed.Count) {
                Notify-LibraryMonitor @($needed | Where-Object id -NotIn $accepted.entry)
            }
            $waitSeconds = if ($route -eq 'native file monitor') { Get-MonitorWaitSeconds } else { 55 }
            $until = [DateTimeOffset]::UtcNow.AddSeconds($waitSeconds)
            while ($accepted.Count -lt $needed.Count -and [DateTimeOffset]::UtcNow -lt $until) {
                Start-Sleep -Seconds 2
                if ($ShouldStop -and (& $ShouldStop)) { break }
                if ((Get-EmbyIdentity) -ne $settings.embyServerId) { break }
                $accepted = @(Confirm-LibraryEntries $needed)
            }
        }
        $indexedNow = $accepted
        $accepted = @($indexedNow | Where-Object {
            $match = $_
            $entry = $needed | Where-Object id -eq $match.entry | Select-Object -First 1
            try { Confirm-OrganizedTitle $entry $match.item } catch { $false }
        })
        $lock = Enter-ProjectLock 'library' 5
        try {
            $current = Get-RefreshState
            $newer = @($current.entries | Where-Object id -NotIn $batch.entries.id)
            # Concurrent publications use distinct IDs and are never acknowledged by an older scan.
            $current.entries = @($current.entries | Where-Object id -NotIn $accepted.entry)
            $current.library_refresh_pending = [bool]$current.entries.Count
            $current.error = if (!$current.library_refresh_pending -or $newer.Count -eq $current.entries.Count) { $null }
                elseif ($blocked) { "$blocked 项的视频或预期字幕不可核验，已保留供复核。$errorText" }
                elseif ($errorText) { $errorText } else { '尚未确认媒体路径或外挂字幕，待下次重试。' }
            $current.lastVerification = [DateTimeOffset]::UtcNow.ToString('o')
            $current.lastVerifiedItemIds = @($accepted | ForEach-Object item)
            if ($indexedNow.Count) {
                $historyPath=Join-Path $stateRoot 'verified-publications.json'
                $history=Read-State $historyPath
                if (!$history) { $history=@{} }
                foreach ($match in $indexedNow) {
                    $entry=$needed | Where-Object id -eq $match.entry | Select-Object -First 1
                    if (!$entry) {continue}
                    $record=$history[$entry.path]
                    if (!$record -or $record.item -ne $match.item) {
                        $record=@{item=$match.item;firstObservedUtc=$current.lastVerification;
                            firstQueuedUtc=$entry.queuedUtc;firstRequestUtc=$requestUtc}
                    }
                    $record.lastConfirmedUtc=$current.lastVerification
                    if ($entry.intakeKey) {
                        $record.intakeKey=$entry.intakeKey
                        $record.state='EMBY_INDEXED'
                        $record.watchability='WATCHABLE'
                    }
                    if ($entry.expectedPoster -and $match.entry -in $accepted.entry) { $record.metadataConfirmedUtc=$current.lastVerification }
                    $history[$entry.path]=$record
                }
                Save-State $historyPath $history
            }
            Save-State $stateFile $current
        } finally { $lock.Dispose() }
        Write-Log 'Library' "方式 $route，确切路径与字幕通过 $($accepted.Count) 项，待处理 $($current.entries.Count) 项。"
        return @{ library_refresh_pending=$current.library_refresh_pending; confirmed=$accepted.Count; method=$route; error=$current.error }
    } finally { $job.Dispose() }
}

function Publish-SintelSubtitles([string]$Video) {
    $lock = Enter-ProjectLock 'mode-A' 1
    try {
        $p = Get-DesktopOwners
        if (!(Get-WslRunning) -or !$p.amane.Count) { Fail '[SUBTITLES] 请先开启影视工作台 A。' }
        $expected = Join-Path $settings.libraryRoot 'Sintel (2010) - AVBD BT\Sintel (2010).mp4'
        if ($Video -and (Assert-PublishedFile $Video) -ne $expected) { Fail '[SUBTITLES] 未找到适用于该发行版的可靠字幕匹配。' }
        $python = (Get-Command python.exe -ErrorAction Stop).Source
        $processor = Join-Path $script:runtimeRoot 'publish-sintel-subtitles.py'
        if (![IO.File]::Exists($processor)) {
            $processor = Join-Path (Split-Path -Parent (Split-Path -Parent $script:runtimeRoot)) 'tools\publish-sintel-subtitles.py'
        }
        try { $summary = Invoke-Native $python @($processor,'--publish') 25 | ConvertFrom-Json }
        catch { Fail '[SUBTITLES] 发行摘要、硬链接身份或字幕内容验证失败，原文件已保留。' }
        $tracks = @([IO.Path]::ChangeExtension($expected,'.zh-CN.srt'),[IO.Path]::ChangeExtension($expected,'.zh-TW.srt'))
        Write-Log 'Subtitles' '已核对 Sintel 的发行文件与简繁字幕。'
        return @{ subtitles=$summary.subtitles; refresh=(Add-LibraryRefresh $expected $tracks '') }
    } finally { $lock.Dispose() }
}
