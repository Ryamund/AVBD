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

function Invoke-IntakeReconciliation {
    $data=Invoke-Native (Get-Command python.exe).Source @('-B',(Join-Path $script:runtimeRoot 'reconcile_intake.py')) 35 | ConvertFrom-Json -AsHashtable
    $lock=Enter-ProjectLock 'download-intake' 4
    try {
        $p=Join-Path $stateRoot 'native-completion.json'
        $verified=Read-State $p
        if(!$verified){$verified=@{}}
        $removed=(Read-State (Join-Path $stateRoot "film-removals.json")) ?? @{}
        foreach($r in $data.candidates){
            if($removed.Contains($r.key)){continue}
            $r.fileTime=[long]116444736000000000+[long][decimal]::Floor(([decimal]$r.mtime)/100)
            $verified[$r.key]=$r
        }
        if($data.candidates.Count){Save-State $p $verified}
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
            if(!$old -or !$r.manual -or $r.provider -ne 'native-thunder' -or
                $old.fileId -ne $r.fileId -or $old.mtime -ne $r.mtime){continue}
            $old.source=$r.source
            $old.taskName=$r.taskName
            if(Test-AvbdTaskCancelled $r.key (Get-AvbdTaskGeneration $old)){continue}
            if($old.stage -eq 'review' -and !$old.userDecision){$old.stage='reprocess'}
            $updated=$true
        }
        foreach($key in $data.retry){
            if(Test-AvbdTaskCancelled $key (Get-AvbdTaskGeneration $journal[$key])){continue}
            if($journal[$key].stage -eq 'done' -and ![IO.File]::Exists($journal[$key].target)){
                $journal[$key].stage='reprocess'
            }
        }
        if($updated -or $data.retry.Count){Save-State $p $journal}
    }finally{$lock.Dispose()}
    $existing=@((Get-RefreshState).entries | ForEach-Object path)
    foreach($path in $data.refresh){
        if($path -in $existing){continue}
        $owners=@($journal.Values | Where-Object target -eq $path)
        if($owners.Count -eq 1){
            $owner=$owners[0]
            if(Test-AvbdTaskCancelled $owner.key (Get-AvbdTaskGeneration $owner)){continue}
            [void](Invoke-AvbdRecordStep $owner 'queue-refresh' {
                Add-LibraryRefresh $path @() '' $true '' $owner.key (Get-AvbdTaskGeneration $owner)
            })
        } elseif(!$owners.Count) {[void](Add-LibraryRefresh $path @() '' $true)}
    }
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

function Invoke-IntakeLink([string]$Source, [string]$Target, [string]$Mode) {
    $python = (Get-Command python.exe -ErrorAction Stop).Source
    $result = Invoke-Native $python @((Join-Path $script:runtimeRoot 'intake_link.py'), $Mode, $Source, $Target) 12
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
    Invoke-AvbdRecordStep $Record 'verify-completion' {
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
}

function Publish-IntakeVideo($Record,[string]$StagingPath='') {
    $root = if ($Record.provider -eq 'thunder') { Join-Path $settings.thunderRoot Completed } else { $settings.completedRoot }
    if($Record.provider -eq 'native-thunder'){
        $config=Read-State (Join-Path $stateRoot 'download-intake-config.json')
        $root=@($config.stageRoot,$settings.completedRoot,(Join-Path $settings.thunderRoot Completed)) |
            Where-Object {$Record.source.StartsWith($_.TrimEnd('\')+'\',[StringComparison]::OrdinalIgnoreCase)} | Select-Object -First 1
        if(!$root){Fail '[INTAKE] 历史完成证明的文件超出项目目录。'}
    }
    $source = Get-IntakePath $root $Record.source
    $target = Get-IntakePath $Record.publishRoot $Record.target
    $handle = [IO.File]::Open($source,'Open','Read','Read')
    try {
        if ($handle.Length -ne [long]$Record.size) { Fail '[INTAKE] 完成文件大小已经变化。' }
        [void](Invoke-AvbdRecordStep $Record 'publish-link' {Invoke-IntakeIdentityLink $source $target $Record 'published'})
        if ($StagingPath) {
            [void](Invoke-AvbdRecordStep $Record 'stage-link' {Invoke-IntakeIdentityLink $source $StagingPath $Record 'staged'})
        }
    } finally { $handle.Dispose() }
    $nfo = Get-IntakePath $Record.publishRoot ([IO.Path]::ChangeExtension($target,'.nfo'))
    if (![IO.File]::Exists($nfo)) {
        Invoke-AvbdRecordStep $Record 'publish-nfo' {
        $temp = $nfo + '.' + [Guid]::NewGuid().ToString('N') + '.tmp'
        try {
            $title = [Security.SecurityElement]::Escape([IO.Path]::GetFileNameWithoutExtension($target))
            [IO.File]::WriteAllText($temp, "<movie><title>$title</title></movie>")
            try { [IO.File]::Move($temp,$nfo) }
            catch [IO.IOException] { if (![IO.File]::Exists($nfo)) { throw } }
        } finally { if ([IO.File]::Exists($temp)) { [IO.File]::Delete($temp) } }
    }
        }
    $expectedTitle = ''
    if ($Record.organized -gt 0) {
        $doc = [xml]::new()
        $doc.XmlResolver = $null
        $doc.Load($nfo)
        $expectedTitle = $doc.SelectSingleNode('/movie/title').InnerText
    }
    [void](Invoke-AvbdRecordStep $Record 'queue-refresh' {Add-LibraryRefresh $target @() '' $true $expectedTitle $Record.key (Get-AvbdTaskGeneration $Record)})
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
    Assert-AvbdTaskNotCancelled $Key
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
        Write-Log 'Intake' "文件 $Key 用户判定 $Choice，原状态 $previous。"
    } finally {$lock.Dispose()}
}

function Invoke-DownloadIntake([string[]]$VideoTypes, [string]$RetryKey = '') {
    $config = Read-State (Join-Path $stateRoot 'download-intake-config.json')
    if (!$config -or !$config.enabled) { return $false }
    $volume = [IO.DriveInfo]::new([IO.Path]::GetPathRoot($settings.completedRoot))
    if ($volume.DriveFormat -ne 'NTFS' -or (Split-Path -Qualifier $config.stageRoot) -ne $volume.Name.TrimEnd('\') -or
        (Split-Path -Qualifier $config.publishRoot) -ne $volume.Name.TrimEnd('\')) {
        Fail '[INTAKE] 完成目录、暂存区和正式库必须位于同一个 NTFS 卷。'
    }
    $lock = Enter-ProjectLock 'download-intake' 1
    try {
        $journal = Join-Path $stateRoot 'download-intake.json'
        $records = Read-State $journal
        if (!$records) { $records = @{} }
        $history=(Read-State (Join-Path $stateRoot 'task-history.json')) ?? @{}
        $removed=(Read-State (Join-Path $stateRoot "film-removals.json")) ?? @{}
        $eligible=@($records.Values | Where-Object {!$removed.Contains($_.key) -and !(Test-AvbdTaskCancelled $_.key (Get-AvbdTaskGeneration $_)) -and (Get-IntakeProvider $_) -in 'th','local' -and !$history.Contains((Get-IntakeProvider $_)+':'+$_.hash)})
        $pendingItem = $eligible | Where-Object {
            $_.stage -in @('refresh','scrape','organize','publish') -or
            ($_.stage -eq 'done' -and $_.outcome -eq 'refresh-request-failed' -and !$_.refreshId -and $_.folder -and $_.discoveredUtc) -or
            ($_.stage -eq 'submit-scan' -and (!$_.retryAfter -or [DateTimeOffset]::Parse($_.retryAfter) -le [DateTimeOffset]::UtcNow))
        } | Sort-Object lastPolledUtc | Select-Object -First 1
        $item = $null
        if (!$RetryKey) { $RetryKey=($eligible | Where-Object stage -eq 'reprocess' | Select-Object -First 1).key }
        if ($RetryKey) {
            Assert-AvbdTaskNotCancelled $RetryKey
            $item = $records[$RetryKey]
            if($item -and $history.Contains((Get-IntakeProvider $item)+':'+$item.hash)){Fail '[INTAKE] 任务已归档或移除。'}
            $confirmed=$false
            if ($item -and $item.stage -in 'done','error','reprocess') {
                try {$confirmed=Confirm-IntakeCompletion $item} catch {Write-Log 'Intake' '当前无法读取该项下载完成证明。'}
            }
            if ($item -and $item.stage -eq 'reprocess' -and !$confirmed) {
                $item.stage='error'; $item.outcome='尚无可核验的完成证明'; $item.retryAfter=[DateTimeOffset]::UtcNow.AddMinutes(10).ToString('o')
                Save-State $journal $records
                return $false
            }
            if (!$confirmed) {
                Fail '[INTAKE] 仅能重新处理已登记且仍有完成证明的任务。'
            }
            Write-Log 'Intake' "重新核对已登记影片 $RetryKey，原处理结果 $($item.outcome)。"
            if (!$item.Contains('siblings')) {
                if ($item.provider -eq 'thunder') { $current=Invoke-AvbdRecordStep $item 'verify-manifest' {Get-ThunderVideos $RetryKey} }
                else { $current=Invoke-AvbdRecordStep $item 'verify-manifest' {Get-ReconciledVideos $RetryKey} }
                if (!$current -or $current.source -ne $item.source) { Fail '[INTAKE] 无法重建历史文件清单。' }
                foreach($field in 'siblings','position','verifiedUtc','hostJob'){ $item[$field]=$current[$field] }
            }
            $item.stage = ''
        }
        if (!$item) {
            $item=Get-ReconciledVideos | Where-Object {!$removed.Contains($_.key) -and (Test-AvbdNewDownloadCandidate $_ $records) -and $_.hash -notin $config.ignoreHashes -and !$history.Contains((Get-IntakeProvider $_)+':'+$_.hash)} | Select-Object -First 1
        }
        if (!$item) {
            try {
                $item = Get-ThunderVideos | Where-Object { !$removed.Contains($_.key) -and (Test-AvbdNewDownloadCandidate $_ $records) -and $_.hash -notin $config.ignoreHashes -and !$history.Contains('th:'+$_.hash) } | Sort-Object size -Descending | Select-Object -First 1
            } catch { Write-Log 'Intake' '暂时无法读取迅雷完成记录。' }
        }
        if (!$item) { $item = $pendingItem }
        if (!$item) {
            $now = [DateTimeOffset]::UtcNow
            $item = $eligible | Where-Object { $_.stage -eq 'error' -and
                (!$_.retryAfter -or [DateTimeOffset]::Parse($_.retryAfter) -le $now) } | Select-Object -First 1
            if (!$item) { return $false }
            $item.retryAfter = $now.AddMinutes(10).ToString('o')
            Save-State $journal $records
            if ($item.Contains('siblings') -and (Confirm-IntakeCompletion $item)) { $item.stage = '' } else { return $false }
        }
        if (!$records.Contains($item.key) -or (Test-AvbdNewDownloadCandidate $item $records)) {
            Register-AvbdNewDownloadMember $item $records
            # Persist schema and generation together before the first Worker admission.
            $initialStage=$item.stage
            if (!$initialStage) {$item.stage='reprocess'}
            Save-State $journal $records
            $item.stage=$initialStage
        }
        Assert-AvbdTaskNotCancelled $item.key (Get-AvbdTaskGeneration $item)
        if (!$item.stage) {
            $item.selection = Invoke-AvbdRecordStep $item 'select-main' {Get-MainVideoDecision $item}
            if($item.userDecision -eq 'main'){
                $item.selection=@{decision='main';reason='用户确认为正片';prior=$item.selection}
            }
            if (!$item.discoveredUtc) {$item.discoveredUtc=[DateTimeOffset]::UtcNow.ToString('o')}
            if ($item.selection.decision -ne 'main') {
                $item.stage=$item.selection.decision
                $item.outcome=$item.selection.reason
                $records[$item.key]=$item
                Save-State $journal $records
                return $false
            }
            $name = [IO.Path]::GetFileName($item.source)
            $subpath = Join-Path $item.key $name
            $stage = Get-IntakePath $config.stageRoot (Join-Path $config.stageRoot $subpath)
            $item.target = Get-IntakePath $config.publishRoot (Join-Path $config.publishRoot $subpath)
            $item.publishRoot = $config.publishRoot
            $item.folder = [IO.Path]::GetDirectoryName($stage)
            $item.stage = 'submit-scan'
            $item.outcome = '等待 Amane 接收扫描'
            $item.scanAttemptUtc=$null
            $item.retryAfter=$null
            $records[$item.key] = $item
            Save-State $journal $records
        }
        if ($item.stage -in 'publish','done' -and $item.outcome -eq 'refresh-request-failed' -and !$item.refreshId) {
            $item.stage='submit-scan'
            $item.scanAttemptUtc=$item.discoveredUtc
        }
        if ($item.stage -eq 'submit-scan') {
            $stage=Get-IntakePath $config.stageRoot (Join-Path $item.folder ([IO.Path]::GetFileName($item.source)))
            $published = $false
            try {
                if (!(Confirm-IntakeCompletion $item)) { Fail '[INTAKE] 下载完成证据有变化。' }
                Publish-IntakeVideo $item -StagingPath $stage
                $published = $true
                if (!$item.firstPublishedUtc) {$item.firstPublishedUtc = [DateTimeOffset]::UtcNow.ToString('o')}
                [void](Invoke-AvbdRecordStep $item 'amane-identity' {Assert-AmaneInstance})
                $task=$null
                if ($item.scanAttemptUtc) {
                    $task=Invoke-AvbdRecordStep $item 'amane-receipt' {Invoke-Native (Get-Command python.exe).Source @('-B',(Join-Path $script:runtimeRoot 'reconcile_intake.py'),
                        '--scan-receipt',$item.folder,[string]$config.libraryId,$item.scanAttemptUtc) 8 | ConvertFrom-Json}
                }
                if (!$task.id) {
                    if (!$item.scanAttemptUtc) {$item.scanAttemptUtc=[DateTimeOffset]::UtcNow.ToString('o')}
                    $item.retryAfter=[DateTimeOffset]::UtcNow.AddMinutes(2).ToString('o')
                    Save-State $journal $records
                    $task = Invoke-AvbdRecordStep $item 'amane-scan' {Get-Amane 'tasks' 'POST' @{type='refresh'; library_id=$config.libraryId;
                        path=$item.folder; recursive=$false; scan=@('add'); scrape=@(); use_cache=@('metadata','trans')}}
                }
                if (!$task.id) { Fail '[INTAKE] Amane 没有返回扫描任务 ID。' }
                $item.refreshId = $task.id
                $item.submittedUtc = [DateTimeOffset]::UtcNow.ToString('o')
                $item.stage = 'refresh'
                $item.deadline = [DateTimeOffset]::UtcNow.AddMinutes(4).ToString('o')
                $item.outcome = 'scan-submitted'
            } catch {
                $item.outcome=Get-SafeError $_
                $item.retryAfter=[DateTimeOffset]::UtcNow.AddMinutes(2).ToString('o')
                Write-Log 'Intake' "扫描提交待重试 $($item.key)。$($item.outcome)"
            }
            $records[$item.key] = $item
            Save-State $journal $records
            return $published
        }
        if ($item.stage -in @('refresh','scrape','organize')) {
            $taskId = switch ($item.stage) { 'refresh' {$item.refreshId} 'scrape' {$item.scrapeId} 'organize' {$item.organizeId} }
            $task = $null
            try { $task = Invoke-AvbdRecordStep $item 'amane-query' {Get-Amane "tasks/$taskId"} } catch {}
            $childActive = [int]$task.child_status.running + [int]$task.child_status.queued + [int]$task.child_status.pending
            $terminal = $task.status -in @('done','failed','cancelled','canceled','interrupted') -and !$childActive
            $item.lastPolledUtc = [DateTimeOffset]::UtcNow.ToString('o')
            if (!$terminal -and [DateTimeOffset]::UtcNow -lt [DateTimeOffset]::Parse($item.deadline)) {
                $item.taskStatus=$task.status
                Save-State $journal $records
                return $false
            }
            if ($item.stage -eq 'refresh') {
                $item.refreshStatus = if ($terminal) { $task.status } else { 'timeout' }
                $item.scrapeFailures = [int]$task.child_status.failed
                $item.outcome = 'refresh-' + $item.refreshStatus
                $item.stage = 'publish'
                if ($terminal -and $task.status -eq 'done') {
                    try {
                        $query = 'media?library_id=' + $config.libraryId + '&search=' + [Uri]::EscapeDataString($item.key)
                        $path = Join-Path $item.folder ([IO.Path]::GetFileName($item.source))
                        $media = @((Invoke-AvbdRecordStep $item 'amane-media' {Get-Amane $query}).items | Where-Object path -eq $path)
                        if ($media.Count -ne 1) { Fail '[INTAKE] 暂未确认唯一的刮削文件。' }
                        $item.mediaId = $media[0].id
                        $scrape = Invoke-AvbdRecordStep $item 'amane-scrape' {Get-Amane 'tasks' POST @{type='scrape';media_id=$item.mediaId;use_cache=@('metadata','trans')}}
                        if (!$scrape.id) { Fail '[INTAKE] 未取得刮削任务编号。' }
                        $item.scrapeId = $scrape.id
                        $item.stage = 'scrape'
                        $item.deadline = [DateTimeOffset]::UtcNow.AddMinutes(4).ToString('o')
                    } catch { $item.outcome = 'scrape-request-failed' }
                }
            } elseif ($item.stage -eq 'scrape') {
                $item.stage = 'publish'
                $item.outcome = if ($terminal) { 'scrape-' + $task.status } else { 'scrape-timeout' }
                if ($terminal -and $task.status -eq 'done' -and $task.result.metadata_id -and (Confirm-IntakeCompletion $item)) {
                    try {
                        $organize = Invoke-AvbdRecordStep $item 'amane-organize' {Get-Amane 'tasks' 'POST' @{type='organize'; library_id=$config.libraryId; media_file_ids=@($item.mediaId)}}
                        if (!$organize.id) { Fail '[INTAKE] Amane 没有返回整理任务 ID。' }
                        $item.organizeId = $organize.id
                        $item.stage = 'organize'
                        $item.deadline = [DateTimeOffset]::UtcNow.AddMinutes(4).ToString('o')
                    } catch { $item.outcome = 'organize-request-failed' }
                }
            } else {
                $item.organizeStatus = if ($terminal) { $task.status } else { 'timeout' }
                $item.organized = [int]$task.result.organized
                $item.organizeSkipped = [int]$task.result.skipped
                $item.outcome = 'organize-' + $item.organizeStatus
                $item.stage = 'publish'
            }
            Save-State $journal $records
            if ($item.stage -ne 'publish') { return $false }
        }
        Assert-AvbdTaskNotCancelled $item.key (Get-AvbdTaskGeneration $item)
        if (!(Confirm-IntakeCompletion $item)) {
            $item.stage = 'error'
            $item.outcome = 'downloader completion no longer confirmed'
            Save-State $journal $records
            Write-Log 'Intake' "当前无法确认任务 $($item.key) 完成，保留原下载路径。"
            return $false
        }
        try {
            $same = if ([IO.File]::Exists($item.target)) {
                $checked = Get-IntakePath $item.publishRoot $item.target
                (Invoke-IntakeLink $item.source $checked 'check') -eq 'same'
            }
            Publish-IntakeVideo $item
            $item.stage = 'done'
            $item.route = if ($same) { 'verified-existing-hardlink' } else { 'fallback-hardlink' }
            $item.completedUtc = [DateTimeOffset]::UtcNow.ToString('o')
            Write-Log 'Intake' "已发布完整视频 $($item.key)，路径方式 $($item.route)，Amane 状态 $($item.outcome)。"
            Save-State $journal $records
            return $true
        } catch {
            $item.stage = 'error'
            $item.outcome = Get-SafeError $_
            Save-State $journal $records
            Write-Log 'Intake' "入库暂未完成，保留源文件 $($item.key)。$($item.outcome)"
            return $false
        }
    } finally { $lock.Dispose() }
}
