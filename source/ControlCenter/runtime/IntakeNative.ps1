function ConvertTo-IntakeAmaneTime($Value) {
    if (!$Value) { return [DateTimeOffset]::MinValue }
    if ($Value -is [datetime] -and $Value.Kind -eq 'Unspecified') {
        return [DateTimeOffset]::new($Value,[TimeSpan]::Zero)
    }
    if ($Value -is [string]) {
        return [DateTimeOffset]::Parse($Value,[Globalization.CultureInfo]::InvariantCulture,
            [Globalization.DateTimeStyles]::AssumeUniversal)
    }
    return [DateTimeOffset]$Value
}

function Get-IntakeAmaneText($Value) {
    if (!$Value) { return '' }
    $safe=([string]$Value -replace 'https?://[^\s]+','[URL]' -replace
        '(?i)\b(token|cookie|authorization|api[_-]?key|password)\s*[:=]\s*[^\r\n]+','$1=[已隐藏]')
    return $safe.Substring(0,[Math]::Min($safe.Length,384))
}

function Get-AvbdIntakeExtensions {
    '.mp4','.mkv','.avi','.mov','.m4v','.webm','.ts','.m2ts','.wmv'
}

function Fail-IntakeNative([string]$Reason,[string]$Message) {
    $problem=[InvalidOperationException]::new($Message)
    $problem.Data['AvbdIntakeReason']=$Reason
    throw $problem
}

function Get-IntakeAmaneBootTime {
    $name=[IO.Path]::GetFileNameWithoutExtension($settings.amaneExe)
    $matches=@(Get-Process -Name $name -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -eq $settings.amaneExe })
    if ($matches.Count -ne 1) { Fail '[INTAKE] 无法确认 Amane 原生观察器对应的启动进程。' }
    $matches[0].StartTime.ToUniversalTime()
}

function Assert-IntakeWatcherExtensions {
    $watcher=(Get-Amane 'config').watcher
    if (!$watcher -or $null -eq $watcher.media_extensions) {
        Fail '[INTAKE] 无法取得 Amane 0.28.0 的原生监听格式。'
    }
    if ($watcher.use_polling) {
        Fail-IntakeNative 'watcher-configuration' '[INTAKE] 专用库要求原生观察器，当前有效配置指定轮询。'
    }
    $extensions=@($watcher.media_extensions)
    if (!$extensions.Count) {
        # 0.28.0 FileWatcher uses LibraryScan defaults for an empty watcher list.
        $extensions=@('.mp4','.mkv','.avi','.wmv','.flv','.mov','.ts','.iso','.strm')
    }
    $missing=@(Get-AvbdIntakeExtensions | Where-Object { $_ -cnotin $extensions } | Sort-Object)
    if ($missing.Count) {
        Fail-IntakeNative 'watcher-configuration' ('[INTAKE] Amane 原生监听缺少 AVBD 正式格式 '+($missing -join '、')+'。')
    }
    $file=Get-Item -LiteralPath (Join-Path $settings.amaneData 'config.toml')
    if ($file.LastWriteTimeUtc -gt (Get-IntakeAmaneBootTime)) {
        Fail-IntakeNative 'watcher-configuration' '[INTAKE] Amane 配置比观察器进程新。需要核实配置已随实例重启加载。'
    }
}

function Get-IntakePathAssociationKey([string]$Path) {
    if (!$Path -or ![IO.Path]::IsPathFullyQualified($Path)) { return }
    try {
        [IO.Path]::GetFullPath($Path.Replace('/','\')).Normalize([Text.NormalizationForm]::FormC)
    } catch { return }
}

function Test-IntakePathAssociation([string]$Left,[string]$Right) {
    $key=Get-IntakePathAssociationKey $Left
    return $key -and [StringComparer]::OrdinalIgnoreCase.Equals($key,(Get-IntakePathAssociationKey $Right))
}

function Set-IntakeNativeAttention($Item,[string]$Reason,[string]$Message,$Now) {
    $Item.retryState='NEEDS_ATTENTION'
    $Item.scheduleUtc=$null
    $Item.nextRetryAt=$null
    $Item.retryReason=$Reason
    $Item.lastFailureReason=$Message
    $Item.lastFailureUtc=$Now.ToString('o')
    $Item.partialState='PARTIAL_FAIL'
}

function Update-IntakeAmaneEvents($Active,$Events,$Config,$Now) {
    $waiting=@($Active | Where-Object { $_.ownerVersion -eq 2 -and $_.scheduleUtc -and $_.stagedUtc })
    $manualScrapes=@($Active | Where-Object { $_.retryState -eq 'NEEDS_ATTENTION' -and $_.retryReason -eq 'terminal-scrape' })
    $queried=@{}
    foreach ($event in $Events) {
        $data=$event.data
        if ($event.type -in 'connection.ready','connection.lost') {
            foreach ($row in $waiting) {
                if ($row.retryState -ne 'RETRY_PENDING') { $row.scheduleUtc=$Now.ToString('o') }
                if ($event.type -eq 'connection.ready') { $row.rootOffset=0 }
            }
            if ($event.type -eq 'connection.ready') {
                foreach ($row in $Active | Where-Object { $_.retryReason -eq 'watcher-configuration' -and $_.stage -eq 'stage-native' }) {
                    $row.scheduleUtc=$Now.ToString('o')
                }
            }
            continue
        }
        if ($event.type -in 'file.discovered','file.removed') {
            if ($data.media_file_id -notmatch '^[1-9][0-9]{0,17}$') { continue }
            $eventPath=Get-IntakePathAssociationKey $data.path
            if (!$eventPath) { continue }
            $paths=@($Active | Where-Object { $_.ownerVersion -eq 2 -and $_.stagedUtc -and
                [StringComparer]::OrdinalIgnoreCase.Equals(
                    ($_.stageAssociationKey ?? (Get-IntakePathAssociationKey $_.stagePath)),$eventPath) })
            if ($paths.Count -ne 1) { continue }
            $row=$paths[0]
            if ($event.type -eq 'file.removed') {
                if ($data.media_file_id -ne $row.mediaId -and $data.media_file_id -ne $row.mediaIdHint) { continue }
                $row.nativeRemovedUtc=$event.timestamp
                if ($row.stage -eq 'done') {
                    Set-IntakeNativeAttention $row 'native-removed' 'Amane 原生索引已移除暂存路径。' $Now
                }
            } elseif ($row.scheduleUtc) {
                if (($row.mediaId -and $row.mediaId -ne $data.media_file_id) -or
                    ($row.mediaIdHint -and $row.mediaIdHint -ne $data.media_file_id)) {
                    Set-IntakeNativeAttention $row 'media-conflict' '同一暂存关联收到不同的 Amane MediaFile ID。' $Now
                    continue
                }
                $row.mediaIdHint=$data.media_file_id
                $row.nativeDiscoveredUtc=$event.timestamp
            }
            if ($row.scheduleUtc -and $row.retryState -ne 'RETRY_PENDING') { $row.scheduleUtc=$Now.ToString('o') }
            $row.lastEventUtc=$event.timestamp
            continue
        }
        if ((!$waiting.Count -and !$manualScrapes.Count) -or $data.task_id -notmatch '^[1-9][0-9]{0,17}$') { continue }
        $id=[long]$data.task_id
        $row=$waiting | Where-Object { $_.scrapeId -eq $id -or $_.organizeId -eq $id } | Select-Object -First 1
        if ($event.type -eq 'task.progress') {
            if ($row) {
                $row.nativeProgress=@{taskId=$id;current=$data.current;total=$data.total;message=(Get-IntakeAmaneText $data.message)}
                $row.lastEventUtc=$event.timestamp
            }
            continue
        }
        if ($event.type -notin 'task.started','task.completed','task.failed' -or $data.type -notin 'scrape','organize') { continue }
        if (!$row -and $queried.Count -lt 8 -and !$queried.ContainsKey($id)) {
            $queried[$id]=$true
            try {
                $task=Get-Amane "tasks/$id"
                if ($task.id -ne $id -or $task.type -ne $data.type) { continue }
                $mediaId=if ($task.type -eq 'scrape') { $task.payload.media_file_id }
                    elseif ($task.payload.library_id -eq $Config.libraryId -and $task.payload.media_file_ids.Count -eq 1) {
                        $task.payload.media_file_ids[0]
                    }
                if (!$mediaId) { continue }
                $row=$waiting | Where-Object { $_.mediaId -eq $mediaId -or $_.mediaIdHint -eq $mediaId } | Select-Object -First 1
                if (!$row -and $event.type -ne 'task.failed') {
                    $row=$manualScrapes | Where-Object { $_.mediaId -eq $mediaId -and
                        (($_.scrapeId -eq $id -and $task.type -eq 'scrape') -or
                         ($task.type -eq 'organize' -and $task.root_task_id -eq $_.scrapeId)) } | Select-Object -First 1
                    if ($row) {
                        $row.retryState=$null
                        $row.retryReason=$null
                    }
                }
                if ($row -and $task.type -eq 'scrape' -and $task.root_task_id -in $null,$id) {
                    $row.scrapeIdHint=$id
                }
            } catch {
                # REST can lag an event. The retry and startup scan derive the same relationship.
                foreach ($pending in $waiting) {
                    if ($pending.retryState -ne 'RETRY_PENDING' -and [DateTimeOffset]$pending.scheduleUtc -gt $Now.AddSeconds(5)) {
                        $pending.scheduleUtc=$Now.AddSeconds(5).ToString('o')
                    }
                }
            }
        }
        if ($row) {
            $row.lastEventUtc=$event.timestamp
            if ($row.retryState -ne 'RETRY_PENDING') { $row.scheduleUtc=$Now.ToString('o') }
        }
    }
}

function Get-IntakeNativeMedia($Item,$Config) {
    $id=$Item.mediaId ?? $Item.mediaIdHint
    if ($id) {
        $media=Get-Amane "media/$id"
        $matches=@($media | Where-Object { $_.id -eq $id -and (Test-IntakePathAssociation $_.path $Item.stagePath) })
    } else {
        $query=[Uri]::EscapeDataString($Item.key)
        $reply=Get-Amane "media?library_id=$($Config.libraryId)&search=$query&limit=20"
        $matches=@($reply.items | Where-Object { Test-IntakePathAssociation $_.path $Item.stagePath })
        if ($reply.total -gt 20) { Fail-IntakeNative 'media-conflict' '[INTAKE] 暂存查询超过范围，无法确认唯一媒体。' }
    }
    if ($matches.Count -gt 1 -or ($id -and !$matches.Count)) {
        Fail-IntakeNative 'media-conflict' '[INTAKE] Amane 暂存路径或媒体编号已有冲突。'
    }
    if ($matches.Count) {
        $media=$matches[0]
        if ($media.library_id -ne $Config.libraryId -or ($null -ne $media.size -and $media.size -ne $Item.size)) {
            Fail-IntakeNative 'media-conflict' '[INTAKE] Amane 媒体库或文件大小与暂存凭证不符。'
        }
        $reported=[IO.Path]::GetFullPath($media.path.Replace('/','\'))
        $differentSpelling=![StringComparer]::Ordinal.Equals($reported,$Item.stagePath)
        if (!$Item.mediaId -or $differentSpelling) {
            $source=Get-IntakeSource $Item
            if ((Invoke-IntakeLink $source $Item.stagePath 'check' $Item.fileId) -ne 'same' -or
                ($differentSpelling -and [IO.File]::Exists($reported) -and
                 (Invoke-IntakeLink $source (Get-IntakePath $Config.stageRoot $reported) 'check' $Item.fileId) -ne 'same')) {
                Fail-IntakeNative 'file-conflict' '[INTAKE] 原生登记路径与已核验的暂存文件身份冲突。'
            }
        }
        if (!$Item.stageAssociationKey) { $Item.stageAssociationKey=Get-IntakePathAssociationKey $Item.stagePath }
        $media
    }
}

function Get-IntakeNativeRoots($Item,$Config) {
    # Amane 0.28.0 lists only roots and omits payload. Read one bounded page and
    # fetch details only inside the staging time window. A wider window is unresolved.
    $limit=12
    $offset=[int]$Item.rootOffset
    $floor=(ConvertTo-IntakeAmaneTime $Item.stagedUtc).AddSeconds(-2)
    $page=Get-Amane "tasks?type=scrape&type=organize&limit=$limit&offset=$offset&sort_by=created_at&order=desc"
    $roots=@()
    if ($offset) { $roots=@($Item.rootMatches | Where-Object {$_}) }
    $entries=@($page.items | Where-Object {$_})
    $pastWindow=$false
    foreach ($summary in $entries) {
        if ((ConvertTo-IntakeAmaneTime $summary.created_at) -lt $floor) { $pastWindow=$true; break }
        $task=Get-Amane "tasks/$($summary.id)"
        if ($task.id -ne $summary.id -or $task.type -ne $summary.type) { Fail '[INTAKE] Amane 任务列表与详情不一致。' }
        if ($task.type -eq 'organize' -and $task.payload.library_id -eq $Config.libraryId -and $Item.mediaId -in $task.payload.media_file_ids) {
            Fail-IntakeNative 'task-conflict' '[INTAKE] 该媒体存在独立整理根，保留现况供复核。'
        }
        if ($task.type -eq 'scrape' -and $task.payload.media_file_id -eq $Item.mediaId -and $task.id -notin $roots) {
            $roots+=@($task.id)
        }
        if ($roots.Count -gt 1) { Fail-IntakeNative 'task-conflict' '[INTAKE] 同一媒体存在多条有效刮削根。' }
    }
    $Item.rootMatches=$roots
    $Item.rootAuditComplete=$pastWindow -or $entries.Count -lt $limit -or ($offset+$limit -ge $page.total)
    $Item.rootOffset=if ($Item.rootAuditComplete) { 0 } else { $offset+$limit }
    if (!$Item.rootAuditComplete) { $Item.scheduleUtc=(Get-IntakeClock).AddSeconds(5).ToString('o') }
    if ($Item.rootOffset -ge 96) {
        $Item.rootOffset=0
        $Item.rootMatches=@()
        Fail-IntakeNative 'task-window' '[INTAKE] 近期根任务超过核验范围。'
    }
}

function Try-IntakeNativeCompensation($Item,$Config,$Media,$Now,[scriptblock]$Checkpoint) {
    if ($Now -lt (ConvertTo-IntakeAmaneTime $Item.stagedUtc).AddMinutes(2)) { return }
    if (!$Media -and !$Item.compensationScanAt) {
        Assert-IntakeAmanePolicy $Config
        Assert-IntakeWatcherExtensions
        $entries=@(Get-ChildItem -LiteralPath $Item.folder -Force)
        if ($entries.Count -ne 1 -or $entries[0].FullName -ne $Item.stagePath -or $entries[0].PSIsContainer) {
            Fail-IntakeNative 'file-conflict' '[INTAKE] 只允许给独占的单文件暂存目录补登记。'
        }
        if ((Invoke-IntakeLink (Get-IntakeSource $Item) $Item.stagePath 'check' $Item.fileId) -ne 'same') {
            Fail-IntakeNative 'file-conflict' '[INTAKE] 补偿前暂存身份已变化。'
        }
        $Item.compensationScanAt=$Now.ToString('o')
        $Item.retryCount=[int]$Item.retryCount+1
        & $Checkpoint
        $Item.compensationScanId=(Get-Amane 'tasks' POST @{type='refresh';library_id=$Config.libraryId;
             path=$Item.folder;recursive=$false;scan=@('add');scrape=@()}).id
    } elseif ($Media -and $Item.compensationScanId -and !$Item.compensationScrapeAt -and
        !$Item.nativeDiscoveredUtc -and $Item.rootAuditComplete -and !$Item.rootMatches.Count -and !$Item.scrapeIdHint) {
        $scan=Get-Amane "tasks/$($Item.compensationScanId)"
        if ($scan.id -ne $Item.compensationScanId -or $scan.type -ne 'refresh' -or $scan.status -ne 'done' -or
            $scan.payload.library_id -ne $Config.libraryId -or !(Test-IntakePathAssociation $scan.payload.path $Item.folder) -or
            $scan.result.added -ne 1 -or $scan.result.scrape -ne 0 -or !$scan.started_at -or !$scan.finished_at -or
            !$Media.created_at -or (ConvertTo-IntakeAmaneTime $Media.created_at) -lt (ConvertTo-IntakeAmaneTime $scan.started_at) -or
            (ConvertTo-IntakeAmaneTime $Media.created_at) -gt (ConvertTo-IntakeAmaneTime $scan.finished_at)) { return }
        Assert-IntakeAmanePolicy $Config
        Assert-IntakeWatcherExtensions
        $Item.compensationScrapeAt=$Now.ToString('o')
        $Item.retryCount=[int]$Item.retryCount+1
        & $Checkpoint
        $Item.scrapeIdHint=(Get-Amane 'tasks' POST @{type='scrape';media_id=$Item.mediaId;use_cache=@('metadata','trans')}).id
    }
}

function Invoke-IntakeNativeStep($Item,$Config,[scriptblock]$Checkpoint,$Now) {
    if ($Item.stage -eq 'stage-native') {
        Assert-IntakeAmanePolicy $Config
        Assert-IntakeWatcherExtensions
        if (!$Item.stagedUtc) {
            $Item.stagedUtc=(Get-IntakeClock).ToString('o')
            $Item.stageAssociationKey=Get-IntakePathAssociationKey $Item.stagePath
            & $Checkpoint
        }
        try { [void](Set-IntakeHardlink $Item $Item.stagePath $Config.stageRoot) }
        catch { Fail-IntakeNative 'file-conflict' (Get-SafeError $_) }
        $Item.stageLinkedUtc=(Get-IntakeClock).ToString('o')
        $Item.stage='native-wait'
        return $false
    }
    $media=Get-IntakeNativeMedia $Item $Config
    if (!$media) {
        Try-IntakeNativeCompensation $Item $Config $null $Now $Checkpoint
        if ($Item.compensationScanAt -and $Now -gt (ConvertTo-IntakeAmaneTime $Item.compensationScanAt).AddMinutes(5)) {
            Fail-IntakeNative 'registration-unconfirmed' '[INTAKE] 单片登记已超过核验窗口，仍未确认唯一媒体。'
        }
        return $false
    }
    $previousStage=$Item.stage
    $Item.mediaId=$media.id
    $Item.lastVerifiedUtc=$Now.ToString('o')
    if (!$Item.scrapeId -or $Item.stage -in 'organize','native-failed' -or
        ($Item.scrapeIdHint -and $Item.scrapeIdHint -ne $Item.scrapeId)) {
        Get-IntakeNativeRoots $Item $Config
    }
    $ids=@(@($Item.scrapeId,$Item.scrapeIdHint)+@($Item.rootMatches) | Where-Object {$_} | Sort-Object -Unique)
    if ($ids.Count -gt 1) { Fail-IntakeNative 'task-conflict' '[INTAKE] Amane 刮削归属冲突，禁止开始第二条链。' }
    if (!$ids.Count) {
        Try-IntakeNativeCompensation $Item $Config $media $Now $Checkpoint
        if (!$Item.scrapeIdHint -and $Item.rootAuditComplete -and
            !$Item.compensationScanAt -and $Now -ge (ConvertTo-IntakeAmaneTime $Item.stagedUtc).AddMinutes(2)) {
            Fail-IntakeNative 'no-native-scrape' '[INTAKE] 媒体已登记但没有确切的原生刮削根。检查番号识别。'
        }
        if (!$Item.scrapeIdHint -and $Item.compensationScanAt -and
            $Now -gt (ConvertTo-IntakeAmaneTime $Item.compensationScanAt).AddMinutes(5)) {
            Fail-IntakeNative 'registration-unconfirmed' '[INTAKE] 单片补偿回执仍不足以证实刮削归属。'
        }
        return $false
    }
    $scrape=Get-Amane "tasks/$($ids[0])"
    if ($scrape.id -ne $ids[0] -or $scrape.type -ne 'scrape' -or $scrape.payload.media_file_id -ne $Item.mediaId -or
        $scrape.root_task_id -notin $null,$scrape.id) {
        Fail-IntakeNative 'task-conflict' '[INTAKE] Amane 刮削根归属校验失败。'
    }
    $Item.scrapeId=$scrape.id
    Set-IntakeTaskTimes $Item 'scrape' $scrape
    $Item.stage='scrape'
    $Item.metadataState='METADATA_PROCESSING'
    if ($scrape.status -in 'pending','queued','running') { return $false }
    if ($scrape.status -ne 'done') {
        $Item.stage='native-failed'
        $Item.nativeFailureTaskId=$scrape.id
        $Item.nativeFailureReason=Get-IntakeAmaneText $scrape.error
        $Item.originalAmaneTaskId=$scrape.id
        $Item.originalTaskTerminated=$scrape.status -in 'failed','cancelled','canceled'
        if ($previousStage -ne 'native-failed') {
            $Item.scheduleUtc=$Now.ToString('o')
            return $false
        }
        $children=Get-Amane "tasks/$($scrape.id)/children?limit=8"
        $reason=if ($Item.nativeFailureReason) { $Item.nativeFailureReason } else { 'Amane 刮削终态没有可用元数据。' }
        $queued=$false
        if (!$Item.firstPublishedUtc -and $Item.rootAuditComplete -and $scrape.status -in 'failed','cancelled','canceled' -and
            $children.total -eq 0 -and !$Item.organizeId) {
            Publish-IntakeVideo $Item
            $Item.outcome='scrape-failed-fallback'
            $queued=$true
        }
        Set-IntakeNativeAttention $Item 'terminal-scrape' $reason $Now
        return $queued
    }
    if (!$scrape.result.metadata_id -or $media.metadata_id -ne $scrape.result.metadata_id) {
        Fail '[INTAKE] 刮削结果没有与确切媒体记录关联。'
    }
    $Item.stage='organize'
    $children=Get-Amane "tasks/$($scrape.id)/children?limit=8"
    $matches=@($children.items | Where-Object type -eq 'organize')
    if ($children.total -gt 8 -or $matches.Count -gt 1) {
        Fail-IntakeNative 'task-conflict' '[INTAKE] 整理后继不唯一或超出核验范围。'
    }
    if (!$matches.Count) {
        if ($scrape.finished_at -and $Now -gt (ConvertTo-IntakeAmaneTime $scrape.finished_at).AddMinutes(2)) {
            Fail-IntakeNative 'missing-organize' '[INTAKE] 已确认刮削完成，原生整理后继仍不存在。'
        }
        return $false
    }
    $child=$matches[0]
    if ($child.link_key -ne "organize:$($Item.mediaId)" -or $child.root_task_id -ne $scrape.id) {
        Fail-IntakeNative 'task-conflict' '[INTAKE] Amane 整理后继语义键或链根不匹配。'
    }
    $organize=Get-Amane "tasks/$($child.id)"
    if ($organize.id -ne $child.id -or $organize.type -ne 'organize' -or $organize.root_task_id -ne $scrape.id -or
        $organize.payload.library_id -ne $Config.libraryId -or $organize.payload.media_file_ids.Count -ne 1 -or
        $organize.payload.media_file_ids[0] -ne $Item.mediaId) {
        Fail-IntakeNative 'task-conflict' '[INTAKE] 整理详情未关联到同一库和媒体。'
    }
    $Item.organizeId=$organize.id
    Set-IntakeTaskTimes $Item 'organize' $organize
    if ($organize.status -in 'pending','queued','running') { return $false }
    if ($organize.status -ne 'done' -or $organize.result.organized -ne 1 -or
        $organize.result.failed -ne 0 -or $organize.result.conflicted -ne 0) {
        $Item.nativeFailureTaskId=$organize.id
        $Item.nativeFailureReason=Get-IntakeAmaneText $organize.error
        if (!$Item.nativeFailureReason) {
            $Item.nativeFailureReason="Amane organize $($organize.status) (organized=$($organize.result.organized), failed=$($organize.result.failed), conflicted=$($organize.result.conflicted))"
        }
        $Item.originalAmaneTaskId=$organize.id
        $Item.originalTaskTerminated=$organize.status -in 'done','failed','cancelled','canceled'
        Set-IntakeNativeAttention $Item 'terminal-organize' $Item.nativeFailureReason $Now
        return $false
    }
    if ($previousStage -ne 'organize') {
        $Item.scheduleUtc=$Now.ToString('o')
        return $false
    }
    if (!$Item.rootAuditComplete) { return $false }
    $Item.stage='publish'
    & $Checkpoint
    return $false
}

function Invoke-IntakeNativeStage($Item,$Config,[scriptblock]$Checkpoint,$Now) {
    try {
        $queued=Invoke-IntakeNativeStep $Item $Config $Checkpoint $Now
        $Item.nativeConsecutiveFailures=0
        $Item.nextRetryAt=$null
        if ($Item.retryState -eq 'RETRY_PENDING' -or
            ($Item.retryReason -eq 'watcher-configuration' -and $Item.stage -eq 'native-wait')) {
            $Item.retryState=$null
            $Item.retryReason=$null
        }
        return $queued
    } catch {
        $problem=$_.Exception
        $message=Get-IntakeAmaneText (Get-SafeError $_)
        $reason=$problem.Data['AvbdIntakeReason']
        if (!$reason -and $message -match '\[AMANE\].*HTTP (400|401|403|422)\b') { $reason='api-configuration' }
        $Item.originalAmaneTaskId=$Item.organizeId ?? $Item.scrapeId ?? $Item.scrapeIdHint
        $status=if ($Item.organizeId) { $Item.organizeStatus } else { $Item.scrapeStatus }
        $Item.originalTaskTerminated=$status -in 'done','failed','cancelled','canceled'
        $verifyConflict=$reason -eq 'task-conflict' -and $Item.retryReason -ne 'task-conflict'
        if (!$reason -or $verifyConflict) {
            $Item.retryCount=[int]$Item.retryCount+1
            $Item.nativeConsecutiveFailures=[int]$Item.nativeConsecutiveFailures+1
            if ($Item.nativeConsecutiveFailures -lt 6) {
                $delay=[Math]::Min(300,15*[Math]::Pow(2,$Item.nativeConsecutiveFailures-1))
                $Item.retryReason=$reason ?? 'native-rest-recheck'
                $Item.nextRetryAt=$Now.AddSeconds($delay).ToString('o')
                $Item.scheduleUtc=$Item.nextRetryAt
                $Item.retryState='RETRY_PENDING'
                $Item.lastFailureReason=$message
                $Item.lastFailureUtc=$Now.ToString('o')
                $Item.partialState='PARTIAL_FAIL'
            } else {
                Set-IntakeNativeAttention $Item 'retry-budget-exhausted' $message $Now
            }
        } else {
            Set-IntakeNativeAttention $Item $reason $message $Now
        }
        Write-Log 'Intake' "影片 $($Item.key) $($Item.retryState)。$message"
        return $false
    }
}
