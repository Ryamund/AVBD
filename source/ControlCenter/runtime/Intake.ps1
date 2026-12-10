function Get-IntakeProvider($r) {
    if($r.originalProvider -eq '迅雷' -or $r.provider -in 'thunder','native-thunder'){return 'th'}
    if($r.provider -eq 'local-file'){return 'local'}
    return 'archived'
}

function Get-ReconciledVideos([string]$Key='') {
    foreach($r in (Read-State (Join-Path $stateRoot 'native-completion.json')).Values){
        if(!$r -or ($Key -and $Key -ne $r.key)){continue}
        $f=Get-Item -LiteralPath $r.source -Force -ErrorAction SilentlyContinue
        if(!$f -or $f.Length -ne $r.size -or $f.LastWriteTimeUtc.ToFileTimeUtc() -ne $r.fileTime){continue}
        if ($Key) {
            $id=Invoke-Native (Get-Command python.exe).Source @('-I','-B','-c','import os,sys; print(os.stat(sys.argv[1]).st_ino)',$r.source) 6
            if ($id -ne $r.fileId){continue}
        }
        $r
    }
}

function Invoke-IntakeReconciliation([switch]$EventOnly) {
    $arguments = @('-B',(Join-Path $script:runtimeRoot 'reconcile_intake.py'))
    if ($EventOnly) { $arguments += '--events' } else { $arguments += '--without-amane' }
    $data=Invoke-Native (Get-Command python.exe).Source $arguments 35 | ConvertFrom-Json -AsHashtable
    $lock=Enter-ProjectLock 'download-intake' 4
    try {
        $p=Join-Path $stateRoot 'native-completion.json'
        $verified=Read-State $p
        if(!$verified){$verified=@{}}
        $proofChanged=$false
        $removed=(Read-State (Join-Path $stateRoot "film-removals.json")) ?? @{}
        foreach($r in $data.candidates){
            if($removed.Contains($r.key)){continue}
            $prior = $verified[$r.key]
            if ($prior -and $prior.fileId -eq $r.fileId -and $prior.mtime -eq $r.mtime -and $prior.source -eq $r.source) {
                $r.verifiedUtc = $prior.verifiedUtc
            } else { $proofChanged=$true }
            $r.fileTime=[long]116444736000000000+[long][decimal]::Floor(([decimal]$r.mtime)/100)
            $verified[$r.key]=$r
        }
        if($proofChanged -or (!$EventOnly -and $data.candidates.Count)){Save-State $p $verified}
        $p=Join-Path $stateRoot 'download-intake.json'
        $journal=Read-State $p
        if(!$journal){$journal=@{}}
        $updated=$false
        if($data.cancelled.Count){
            $hp=Join-Path $stateRoot 'task-history.json'
            $history=(Read-State $hp) ?? @{}
            foreach($event in $data.cancelled){
                $identity='th:'+$event.hash
                if($history.Contains($identity)){continue}
                $keys=@($journal.Keys | Where-Object {$_ -like "$($event.hash)-*" -and (Get-IntakeProvider $journal[$_]) -eq 'th'})
                if($keys.Count){continue} # Published or processing files retain their own lifecycle.
                $history[$identity]=@{hash=$event.hash;task=$event.task;name=$event.name;action='archive';provider='迅雷';at=[DateTimeOffset]::UtcNow.ToString('o')}
            }
            Save-State $hp $history
        }
        foreach($r in $data.candidates){
            $old=$journal[$r.key]
            if(!$old -or $old.provider -ne 'native-thunder' -or !$r.manual -or $r.provider -ne 'native-thunder' -or
                $old.fileId -ne $r.fileId -or $old.mtime -ne $r.mtime){continue}
            if ($old.target -and [IO.Path]::GetFileName($old.source) -ne [IO.Path]::GetFileName($r.source)) { continue }
            if ($old.source -eq $r.source -and $old.taskName -eq $r.taskName) { continue }
            $old.source=$r.source
            $old.taskName=$r.taskName
            if($old.stage -eq 'review' -and !$old.userDecision){$old.stage='reprocess'}
            $updated=$true
        }
        foreach($key in $data.retry){
            if($journal[$key].stage -eq 'done' -and ![IO.File]::Exists($journal[$key].target)){
                $journal[$key].stage='reprocess'
            }
        }
        if($updated -or $data.retry.Count){Save-State $p $journal}
    }finally{$lock.Dispose()}
    if ($EventOnly) { return ($proofChanged -or $updated) }
    $existing=@((Get-RefreshState).entries | ForEach-Object path)
    foreach($path in $data.refresh){if($path -notin $existing){[void](Add-LibraryRefresh $path @() '' $true)}}
    Save-State (Join-Path $stateRoot 'reconciliation-status.json') @{checkedUtc=[DateTimeOffset]::UtcNow.ToString('o');candidates=$data.candidates.Count;retry=$data.retry.Count;refresh=$data.refresh.Count;unconfirmed=$data.unconfirmed.Count;manualIssues=$data.manualIssues}
    if($data.unconfirmed.Count){Write-Log 'Intake' "历史文件身份待核实：$($data.unconfirmed -join ', ')。"}
}

function Get-IntakePath([string]$Root, [string]$Path) {
    $root = [IO.Path]::GetFullPath($Root).TrimEnd('\')
    if (![IO.Path]::IsPathFullyQualified($Path)) { Fail '[INTAKE] 需要绝对文件路径。' }
    $full = [IO.Path]::GetFullPath($Path)
    if (!$full.StartsWith($root + '\',[StringComparison]::OrdinalIgnoreCase) -or $full.Substring(2).Contains(':')) {
        Fail '[INTAKE] 文件路径超出指定项目目录。'
    }
    $current = $full
    while ($current) {
        $node = Get-Item -LiteralPath $current -Force -ErrorAction SilentlyContinue
        if ($node -and ($node.Attributes -band [IO.FileAttributes]::ReparsePoint)) { Fail '[INTAKE] 文件路径包含重解析点。' }
        $current = [IO.Path]::GetDirectoryName($current)
    }
    return $full
}

function Invoke-IntakeLink([string]$Source, [string]$Target, [string]$Mode, [string]$FileId='') {
    $python = (Get-Command python.exe -ErrorAction Stop).Source
    $arguments = @((Join-Path $script:runtimeRoot 'intake_link.py'), $Mode, $Source, $Target)
    if ($FileId) { $arguments += $FileId }
    $result = Invoke-Native $python $arguments 12
    return $result
}

function Invoke-IntakeIdentityLink([string]$Source, [string]$Target, $Record, [string]$Role, [switch]$ExistingOnly) {
    $python = (Get-Command python.exe -ErrorAction Stop).Source
    $command = if ($ExistingOnly) { 'authorized-existing-link' } else { 'authorized-link' }
    $arguments = @('-B',(Join-Path $script:runtimeRoot 'intake_link.py'),
        $command,$Source,$Target,$stateRoot,[string]$Record.key,$Role)
    if ($Record.fileId) { $arguments += [string]$Record.fileId }
    elseif ($Record.provider -eq 'thunder' -and $settings.thunderRoot) {
        $arguments += @('-',[string]$settings.thunderRoot)
    } else { Fail '[INTAKE] IDENTITY_UNPROVEN：缺少原件文件对象身份。' }
    $raw = Invoke-Native $python $arguments 210 @(0,1)
    try { $result = ConvertFrom-Json -InputObject $raw -AsHashtable -ErrorAction Stop }
    catch { Fail '[INTAKE] IDENTITY_UNPROVEN：来源授权返回无法核验。' }
    if ($result.status -eq 'error' -and $result.error -is [string] -and $result.error) {
        Fail "[INTAKE] $($result.error)"
    }
    if ($result.status -isnot [string] -or $result.status -notin 'same','linked') {
        Fail '[INTAKE] IDENTITY_UNPROVEN：来源授权未确认目标路径。'
    }
    return $result.status
}

function Confirm-IntakeCompletion($Record) {
    if ($Record.provider -in 'native-thunder','local-file') {
        $verified=@(Get-ReconciledVideos $Record.key)
        return $verified.Count -eq 1 -and $verified[0].source -eq $Record.source -and $verified[0].size -eq $Record.size
    }
    if ($Record.provider -eq 'thunder') {
        $match = @(Get-ThunderVideos $Record.key)
        return $match.Count -eq 1 -and $match[0].source -eq $Record.source -and $match[0].size -eq $Record.size
    }
    return $false
}

function Get-IntakeSource($Record) {
    $root = if ($Record.provider -eq 'thunder') { Join-Path $settings.thunderRoot Completed } else { $settings.completedRoot }
    if ($Record.provider -eq 'native-thunder') {
        $config = Read-State (Join-Path $stateRoot 'download-intake-config.json')
        $root = @($config.stageRoot,$settings.completedRoot,(Join-Path $settings.thunderRoot Completed)) |
            Where-Object { $_ -and $Record.source.StartsWith($_.TrimEnd('\')+'\',[StringComparison]::OrdinalIgnoreCase) } | Select-Object -First 1
        if (!$root) { Fail '[INTAKE] 历史完成证明的文件超出项目目录。' }
    }
    Get-IntakePath $root $Record.source
}

function Set-IntakeHardlink($Item,[string]$Target,[string]$Root) {
    if (!(Confirm-IntakeCompletion $Item)) { Fail '[INTAKE] 文件完成证明已变化。' }
    $source = Get-IntakeSource $Item
    $path = Get-IntakePath $Root $Target
    $handle = [IO.File]::Open($source,'Open','Read','Read')
    try {
        if ($handle.Length -ne [long]$Item.size -or
            ($Item.mtime -and [IO.File]::GetLastWriteTimeUtc($source).ToFileTimeUtc() -ne
                (116444736000000000L + [long][decimal]::Floor(([decimal]$Item.mtime)/100)))) {
            Fail '[INTAKE] 完成文件的大小或写入时间已经变化。'
        }
        if (!$Item.fileId) { Fail '[INTAKE] 缺少已核验的 NTFS 文件身份。' }
        $role = if ($Item.target -and $path -eq $Item.target) { 'published' } else { 'staged' }
        $result = Invoke-IntakeIdentityLink $source $path $Item $role
        if ($result -notin 'same','linked') { Fail '[INTAKE] 硬链接目标冲突或文件身份已经变化，已保留原件。' }
        return $result
    } finally { $handle.Dispose() }
}

function Publish-IntakeVideo($Item,[string]$Title='') {
    $target = Get-IntakePath $Item.publishRoot $Item.target
    $nfo = Get-IntakePath $Item.publishRoot ([IO.Path]::ChangeExtension($target,'.nfo'))
    $link = if ($Title -or $Item.stage -eq 'legacy-verify') {
        if (!(Confirm-IntakeCompletion $Item)) { Fail '[INTAKE] 文件完成证明已变化。' }
        Invoke-IntakeIdentityLink (Get-IntakeSource $Item) $target $Item 'published' -ExistingOnly
    } else { Set-IntakeHardlink $Item $target $Item.publishRoot }
    $Item.integrityState = 'FILE_VERIFIED'
    if (!$Title -and ![IO.File]::Exists($nfo)) {
        $temp = $nfo + '.' + [Guid]::NewGuid().ToString('N') + '.tmp'
        try {
            $name = [Security.SecurityElement]::Escape([IO.Path]::GetFileNameWithoutExtension($target))
            [IO.File]::WriteAllText($temp, "<movie><title>$name</title></movie>")
            $stub = (Get-FileHash -LiteralPath $temp).Hash
            try { [IO.File]::Move($temp,$nfo); $Item.fallbackNfoHash = $stub }
            catch [IO.IOException] { if (![IO.File]::Exists($nfo)) { throw } }
        } finally { if ([IO.File]::Exists($temp)) { [IO.File]::Delete($temp) } }
    }
    $Item.route = if ($Title) { 'amane-hardlink' } elseif ($link -eq 'linked') { 'fallback-hardlink' } else { 'verified-existing-hardlink' }
    $poster = if ($Title) { Join-Path ([IO.Path]::GetDirectoryName($target)) 'poster.jpg' } else { '' }
    [void](Add-LibraryRefresh $target @() '' $true $Title $poster $Item.key)
    $Item.publicationState = 'PUBLISHED'
    if (!$Item.firstPublishedUtc) { $Item.firstPublishedUtc = (Get-IntakeClock).ToString('o') }
}
function Get-MainVideoDecision($Item) {
    $inputPath=Join-Path $stateRoot ('select-'+[guid]::NewGuid().ToString('N')+'.json')
    try {
        Save-State $inputPath $Item
        $probe=Join-Path (Split-Path -Parent $settings.embyExe) 'ffprobe.exe'
        $raw=Invoke-Native (Get-Command python.exe).Source @('-B',(Join-Path $script:runtimeRoot 'select_video.py'),$inputPath,$settings.avdbDatabase,$probe) 8
        return $raw | ConvertFrom-Json -AsHashtable
    } finally {if([IO.File]::Exists($inputPath)){[IO.File]::Delete($inputPath)}}
}

function Set-FileClassification([string]$Key,[string]$Choice) {
    if ($Key -notmatch '^[a-f0-9]{40,64}-[0-9]+$' -or $Choice -notin 'main','extra','review') {Fail '[INTAKE] 文件或选择无效。'}
    $lock=Enter-ProjectLock 'download-intake' 4
    try {
        $path=Join-Path $stateRoot 'download-intake.json'
        $rows=Read-State $path
        $item=$rows[$Key]
        if (!$item -or ($item.stage -notin 'review','excluded','done') -or ($item.target -and [IO.File]::Exists($item.target))) {
            Fail '[INTAKE] 已发布、处理中或状态已变化的文件不能在此纠正。'
        }
        $previous=$item.stage
        $item.decisionUtc=[DateTimeOffset]::UtcNow.ToString('o')
        $item.userDecision=$Choice
        $item.decisions=@($item.decisions | Where-Object {$_})+@(@{at=$item.decisionUtc;from=$previous;to=$Choice})
        $item.stage=@{main='reprocess';extra='excluded';review='review'}[$Choice]
        $item.outcome=@{main='已确认为正片，等待完成证明';extra='用户确认为附带视频';review='用户保留待确认'}[$Choice]
        Save-State $path $rows
        Save-State (Join-Path $stateRoot 'intake-queue-wake.json') @{at=$item.decisionUtc}
        Write-Log 'Intake' "文件 $Key 用户判定 $Choice，原状态 $previous。"
    } finally {$lock.Dispose()}
}

function Get-IntakeClock { [DateTimeOffset]::UtcNow }

function Assert-IntakeAmanePolicy($Config) {
    [void](Assert-AmaneInstance)
    $libraries = @((Get-Amane 'libraries').items)
    $library = $libraries | Where-Object id -eq $Config.libraryId | Select-Object -First 1
    $template = $Config.publishRoot.TrimEnd('\').Replace('\','/') + '/{raw_relpath}'
    if ($library.id -ne $Config.libraryId -or $library.path -ne $Config.stageRoot -or
        $library.automation -ne 'scrape' -or $library.ingest -ne 'native' -or !$library.recursive -or !$library.auto_organize -or $library.move_mode -ne 'hardlink' -or
        $library.video_template -ne $template -or $library.link_template -or !$library.write_nfo -or
        $library.nfo_template -or $library.poster_template -or $library.thumb_template -or $library.fanart_template -or
        $library.extrafanart_template -or $library.subtitle_template -or
        'poster' -notin @($library.copy_resources) -or 'trailer' -in @($library.copy_resources)) {
        Fail '[INTAKE] Amane 专用库须保留递归原生刮削、自动整理、硬链接与已核定的旁车模板。'
    }
    $stage = [IO.Path]::GetFullPath($Config.stageRoot).TrimEnd('\')+'\'
    foreach ($other in $libraries | Where-Object { $_.id -ne $library.id -and $_.automation -ne 'none' }) {
        $root = [IO.Path]::GetFullPath($other.path).TrimEnd('\')+'\'
        if ($stage.StartsWith($root,[StringComparison]::OrdinalIgnoreCase) -or
            $root.StartsWith($stage,[StringComparison]::OrdinalIgnoreCase)) {
            Fail '[INTAKE] 其他启用发现自动化的 Amane 库覆盖此暂存路径。'
        }
    }
}

function Get-IntakeOrganizedTitle($Item) {
    $target = Get-IntakePath $Item.publishRoot $Item.target
    if ((Invoke-IntakeLink (Get-IntakeSource $Item) $target 'check' $Item.fileId) -ne 'same') {
        Fail '[INTAKE] Amane 的正式文件未通过 NTFS 硬链接核验。'
    }
    $nfo = Get-IntakePath $Item.publishRoot ([IO.Path]::ChangeExtension($target,'.nfo'))
    $poster = Get-IntakePath $Item.publishRoot (Join-Path ([IO.Path]::GetDirectoryName($target)) 'poster.jpg')
    if (!(Test-Path -LiteralPath $poster -PathType Leaf) -or (Get-Item -LiteralPath $poster).Length -le 0) {
        Fail '[INTAKE] Amane 未生成正式海报。'
    }
    $doc = [Xml.XmlDocument]::new()
    $doc.XmlResolver = $null
    $doc.Load($nfo)
    $title = $doc.SelectSingleNode('/movie/title').InnerText
    if (!$title -or ($Item.fallbackNfoHash -and (Get-FileHash -LiteralPath $nfo).Hash -eq $Item.fallbackNfoHash)) {
        Fail '[INTAKE] NFO 尚未从降级占位更新。'
    }
    $title
}

function Set-IntakeTaskTimes($Item,[string]$Phase,$Task) {
    $Item[$Phase+'CreatedUtc'] = $Task.created_at
    $Item[$Phase+'StartedUtc'] = $Task.started_at
    $Item[$Phase+'FinishedUtc'] = $Task.finished_at
    $Item[$Phase+'Status'] = $Task.status
}

function Get-IntakeDigest($Item) {
    if ($Item.contentSha256) { return $Item.contentSha256 }
    $source = Get-IntakeSource $Item
    $handle = [IO.File]::Open($source,'Open','Read','Read')
    try {
        if ($handle.Length -ne $Item.size -or !$Item.fileId -or !$Item.mtime -or
            [IO.File]::GetLastWriteTimeUtc($source).ToFileTimeUtc() -ne
                (116444736000000000L + [long][decimal]::Floor(([decimal]$Item.mtime)/100)) -or
            (Invoke-IntakeLink $source $source 'check' $Item.fileId) -ne 'same') { return }
        $importDigest = [IO.DirectoryInfo]::new([IO.Path]::GetDirectoryName($source)).Name
        $Item.contentSha256 = if ($Item.provider -eq 'local-file' -and $importDigest -match '^[a-f0-9]{64}$') { $importDigest }
            else { (Get-FileHash -InputStream $handle).Hash.ToLowerInvariant() }
        return $Item.contentSha256
    } finally { $handle.Dispose() }
}

function Invoke-IntakeStage($Item,$Config,[scriptblock]$Checkpoint) {
    $now = Get-IntakeClock
    $Item.lastExecutionUtc = $now.ToString('o')
    $Item.scheduleUtc = $now.AddSeconds(30).ToString('o')
    try {
        if ($Item.stage -in 'ready','reprocess','error') {
            $current = @(if ($Item.provider -eq 'thunder') { Get-ThunderVideos $Item.key } else { Get-ReconciledVideos $Item.key })
            if ($current.Count -ne 1 -or $current[0].source -ne $Item.source -or
                ($Item.fileId -and ($Item.fileId -ne $current[0].fileId -or $Item.mtime -ne $current[0].mtime))) {
                Fail '[INTAKE] 无法核对与原记录一致的完成证明。'
            }
            foreach ($field in 'fileId','mtime','siblings','position','verifiedUtc','thunderTaskId','hostDoneUtc') {
                if ($current[0][$field]) { $Item[$field] = $current[0][$field] }
            }
            if (!$Item.thunderTaskId -and $Item.provider -eq 'native-thunder') { $Item.thunderTaskId = $Item.hostJob }
            $Item.integrityState = 'FILE_VERIFIED'
            if (!$Item.fileVerifiedUtc) { $Item.fileVerifiedUtc = (Get-IntakeClock).ToString('o') }
            $Item.selection = Get-MainVideoDecision $Item
            if ($Item.userDecision -eq 'main') { $Item.selection = @{decision='main';reason='用户确认为正片';prior=$Item.selection} }
            if ($Item.selection.decision -ne 'main') {
                $Item.stage = $Item.selection.decision
                $Item.outcome = $Item.selection.reason
                $Item.scheduleUtc = $null
                return $false
            }
            $subpath = Join-Path $Item.key ([IO.Path]::GetFileName($Item.source))
            if (!$Item.target) { $Item.target = Get-IntakePath $Config.publishRoot (Join-Path $Config.publishRoot $subpath) }
            $Item.publishRoot = $Config.publishRoot
            $Item.stagePath = Get-IntakePath $Config.stageRoot (Join-Path $Config.stageRoot $subpath)
            $Item.folder = [IO.Path]::GetDirectoryName($Item.stagePath)
            if ($Item.metadataState -eq 'METADATA_READY') { $Item.stage = 'publish' }
            elseif ($Item.ownerVersion -lt 2 -and ($Item.refreshId -or $Item.scrapeId -or $Item.organizeId)) {
                $Item.stage = 'legacy-verify'
            } else {
                $Item.metadataState = 'METADATA_PENDING'
                $Item.organizationOwner = 'Amane'
                $Item.ownerVersion = 2
                $Item.stage = 'stage-native'
            }
            & $Checkpoint
        }
        if ($Item.stage -in 'stage-native','native-wait','scrape','organize','native-failed') {
            $queued=Invoke-IntakeNativeStage $Item $Config $Checkpoint $now
            if ($Item.stage -ne 'publish') { return $queued }
        }
        if ($Item.stage -eq 'legacy-verify') {
            $legacySource=Get-IntakeSource $Item
            $legacyTarget=Get-IntakePath $Item.publishRoot $Item.target
            if ((Invoke-IntakeLink $legacySource $legacyTarget 'check' $Item.fileId) -ne 'same') {
                Fail '[INTAKE] 旧任务整理状态未明确，保留原任务等待核实。'
            }
            $Item.partialState='PARTIAL_FAIL'
            $Item.outcome='legacy-verified-existing-hardlink'
        }
        if ($Item.stage -in 'publish','legacy-verify') {
            if (($Item.ownerVersion -eq 2 -and $Item.stage -eq 'publish') -or $Item.metadataState -eq 'METADATA_READY') {
                $Item.expectedTitle=Get-IntakeOrganizedTitle $Item
                $Item.organized=1
                $Item.organizationState='ORGANIZATION_COMPLETE'
                $Item.metadataState='METADATA_READY'
                if (!$Item.metadataReadyUtc) { $Item.metadataReadyUtc=(Get-IntakeClock).ToString('o') }
                $Item.outcome='organize-done'
            }
            Publish-IntakeVideo $Item $Item.expectedTitle
            $Item.stage='done'
            $Item.completedUtc=(Get-IntakeClock).ToString('o')
            $Item.scheduleUtc=$null
            $Item.retryState=$null
            if ($Item.metadataState -eq 'METADATA_READY') { $Item.partialState=$null }
            return $true
        }
        return $false
    } catch {
        $Item.lastFailureReason=Get-SafeError $_
        $Item.lastFailureUtc=(Get-IntakeClock).ToString('o')
        $Item.outcome=$Item.lastFailureReason
        $Item.retryState='RETRY_PENDING'
        $Item.partialState='PARTIAL_FAIL'
        $Item.retryCount=[int]$Item.retryCount+1
        if ($Item.stage -in 'ready','error','reprocess') { $Item.stage='error' }
        $Item.scheduleUtc=$now.AddMinutes(2).ToString('o')
        Write-Log 'Intake' "影片 $($Item.key) 等待恢复。$($Item.lastFailureReason)"
        return $false
    } finally {
        & $Checkpoint
    }
}
function Invoke-DownloadIntake([string[]]$VideoTypes, [string]$RetryKey = '', [switch]$Discover, [object[]]$AmaneEvents=@()) {
    $config = Read-State (Join-Path $stateRoot 'download-intake-config.json')
    if (!$config -or !$config.enabled) { return @{queued=$false;nextUtc=$null} }
    $volume = [IO.DriveInfo]::new([IO.Path]::GetPathRoot($settings.completedRoot))
    if ($volume.DriveFormat -ne 'NTFS' -or (Split-Path -Qualifier $config.stageRoot) -ne $volume.Name.TrimEnd('\') -or
        (Split-Path -Qualifier $config.publishRoot) -ne $volume.Name.TrimEnd('\') -or
        !([IO.Path]::GetFullPath($config.publishRoot)+'\').StartsWith($settings.libraryRoot.TrimEnd('\')+'\',[StringComparison]::OrdinalIgnoreCase)) {
        Fail '[INTAKE] 完成目录、暂存区和正式库必须位于同一个 NTFS 卷，正式路径必须属于项目媒体库。'
    }
    $lock = Enter-ProjectLock 'download-intake' 1
    try {
        $now = Get-IntakeClock
        $journal = Join-Path $stateRoot 'download-intake.json'
        $records = (Read-State $journal) ?? @{}
        $history = (Read-State (Join-Path $stateRoot 'task-history.json')) ?? @{}
        $removed = (Read-State (Join-Path $stateRoot 'film-removals.json')) ?? @{}
        $active = @($records.Values | Where-Object {!$_.intakeAliasOf -and !$removed.Contains($_.key) -and
            (Get-IntakeProvider $_) -in 'th','local' -and !$history.Contains((Get-IntakeProvider $_)+':'+$_.hash)})
        $checkpoint = { Save-State $journal $records }
        if ($Discover) {
            $sources = @(try { Get-ThunderVideos } catch { Write-Log 'Intake' '暂时无法读取迅雷桥接完成记录。' })
            $sources += @(try { Get-ReconciledVideos } catch { Write-Log 'Intake' '暂时无法读取入库完成凭证。' })
            $identities = @{}
            $sizes = @{}
            foreach ($row in $active) {
                if ($row.fileId -and $row.stage -notin 'excluded','review') {
                    $identities["$($row.fileId)/$($row.mtime)/$($row.size)"] = $row
                    $sizes[[string]$row.size] += @($row)
                }
            }
            $added = @()
            foreach ($row in $sources) {
                if ($records.Contains($row.key) -or $removed.Contains($row.key) -or
                    $row.hash -in $config.ignoreHashes -or $history.Contains((Get-IntakeProvider $row)+':'+$row.hash)) { continue }
                $identity = "$($row.fileId)/$($row.mtime)/$($row.size)"
                $owner = $identities[$identity]
                if (!$owner -and $row.fileId) {
                    foreach ($prior in $sizes[[string]$row.size]) {
                        if ($prior.provider -eq $row.provider) { continue }
                        try {
                            $digest = Get-IntakeDigest $row
                            if ($digest -and $digest -eq (Get-IntakeDigest $prior)) { $owner=$prior; break }
                        } catch { Write-Log 'Intake' '等长跨来源文件的内容比对暂不可用，仍按已核验文件身份处理。' }
                    }
                }
                if ($row.fileId -and $owner) {
                    if (!$owner.sources) { $owner.sources = @() }
                    if ($row.key -notin @($owner.sources | ForEach-Object key)) {
                        $owner.sources += @(@{key=$row.key;provider=$row.provider;source=$row.source;hostJob=$row.hostJob})
                    }
                    # Existing readers exclude archived records. Keep the alias after the owner is removed.
                    $row.stage = 'archived-user'
                    $row.intakeAliasOf = $owner.key
                    $records[$row.key] = $row
                    continue
                }
                $row.stage = 'ready'
                $row.ownerVersion = 2
                $row.retryCount = 0
                $row.organizationOwner = 'Amane'
                $row.discoveredUtc = $now.ToString('o')
                $row.scheduleUtc = $row.discoveredUtc
                $records[$row.key] = $row
                $added += $row
                if ($row.fileId) { $identities[$identity] = $row; $sizes[[string]$row.size] += @($row) }
            }
            $active += $added
            & $checkpoint
        }
        $confirmed=(Read-State (Join-Path $stateRoot 'verified-publications.json')) ?? @{}
        $syncChanged=$false
        foreach ($row in $active | Where-Object target) {
            $entry=$confirmed[$row.target]
            if ($entry -and $entry.intakeKey -eq $row.key -and
                ($row.embyItemId -ne $entry.item -or $row.embyConfirmedUtc -ne $entry.lastConfirmedUtc)) {
                $row.embyItemId=$entry.item
                $row.embyConfirmedUtc=$entry.lastConfirmedUtc
                $row.embyState='EMBY_INDEXED'
                $syncChanged=$true
            }
        }
        if ($AmaneEvents.Count) {
            Update-IntakeAmaneEvents $active $AmaneEvents $config $now
            $syncChanged=$true
        }
        if ($syncChanged) { & $checkpoint }
        foreach ($row in $active) {
            if (!$row.scheduleUtc -and $row.stage -in 'reprocess','error' -and (!$row.ownerVersion -or $row.stage -eq 'reprocess')) {
                $row.scheduleUtc = $now.ToString('o')
            }
            if ($row.ownerVersion -eq 1 -and $row.stage -in 'refresh','submit-scrape','scrape','organize' -and
                $row.stagePath -and $row.fileId -and [IO.File]::Exists($row.stagePath)) {
                $row.ownerVersion=2
                $row.stagedUtc=$row.scanAttemptUtc ?? $row.discoveredUtc
                $row.stage='native-wait'
                $row.scheduleUtc=$now.ToString('o')
            } elseif ($row.ownerVersion -ne 2 -and $row.stage -in 'submit-scan','submit-scrape','refresh','scrape','organize','publish') {
                # Old intents can have two independent organizer roots. Recover the file, preserve those IDs.
                $row.ownerVersion = -1
                $row.organizationOwner = 'legacy-unconfirmed'
                $row.publishRoot = $config.publishRoot
                $row.partialState = 'PARTIAL_FAIL'
                $row.stage = 'legacy-verify'
                $row.scheduleUtc = $now.ToString('o')
            }
        }
        $item = if ($RetryKey) { $active | Where-Object key -eq $RetryKey | Select-Object -First 1 }
        else { $active | Where-Object { $_.scheduleUtc -and [DateTimeOffset]$_.scheduleUtc -le $now } |
            Sort-Object { ([DateTimeOffset]$_.scheduleUtc).UtcTicks },{ (ConvertTo-IntakeAmaneTime $_.discoveredUtc).UtcTicks },key |
            Select-Object -First 1 }
        $queued = $false
        if ($item -and $item.stage -ne 'done') {
            if ($item.ownerVersion -eq -1 -and !$item.fileId) {
                $proof = if ($item.provider -eq 'thunder') { Get-ThunderVideos $item.key } else { Get-ReconciledVideos $item.key }
                if ($proof.source -eq $item.source -and $proof.size -eq $item.size) {
                    $item.fileId = $proof.fileId
                    $item.mtime = $proof.mtime
                    $item.integrityState = 'FILE_VERIFIED'
                }
            }
            $queued = Invoke-IntakeStage $item $config $checkpoint
        }
        $next = ($active | Where-Object scheduleUtc | Sort-Object { ([DateTimeOffset]$_.scheduleUtc).UtcTicks } | Select-Object -First 1).scheduleUtc
        return @{queued=$queued;nextUtc=$next}
    } finally { $lock.Dispose() }
}

. (Join-Path $PSScriptRoot 'IntakeNative.ps1')

