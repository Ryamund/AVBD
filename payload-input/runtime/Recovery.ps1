function Invoke-FilmRecovery {
    if($TaskHash -notmatch '^(?:[a-f0-9]{40}|[a-f0-9]{64})$' -or
        ($TaskKey -ne $TaskHash -and $TaskKey -notmatch "^$TaskHash-[0-9]+$") -or
        ($LibraryId -and $LibraryId -notmatch '^\d+$')) {Fail '[RECOVERY] 任务标识无效。'}
    if($Recovery -notin 'archive','remove','folder','library','picker'){
        $instance=if($Provider -eq 'th'){Get-AvbdDownloadInstance $TaskHash -Optional}
        if($instance){Assert-AvbdTaskNotCancelled $instance.key $instance.taskGeneration}
        if($TaskKey -match '^[a-f0-9]{40,64}-[0-9]+$'){Assert-AvbdTaskNotCancelled $TaskKey}
        else {
            $rows=Read-State (Join-Path $stateRoot 'download-intake.json')
            foreach($key in @($rows.Keys | Where-Object {$_ -like "$TaskHash-*"})){
                if($instance -and $rows[$key].downloadInstanceKey -and
                    ($rows[$key].downloadInstanceKey -cne $instance.key -or $rows[$key].downloadInstanceGeneration -cne $instance.taskGeneration)){continue}
                Assert-AvbdTaskNotCancelled $key (Get-AvbdTaskGeneration $rows[$key])
            }
        }
    }
    $config=Read-State (Join-Path $stateRoot 'download-intake-config.json')
    $lock=Enter-ProjectLock 'manual-film-recovery' 3
    try {
        $historyPath=Join-Path $stateRoot 'task-history.json'
        $history=(Read-State $historyPath) ?? @{}
        $identity="${Provider}:$TaskHash"
        if($history.Contains($identity) -and $Recovery -notin 'archive','remove'){Fail '[RECOVERY] 此任务已结束或移除。'}
        if($history.Contains($identity) -and $history[$identity].action -eq 'remove' -and $Recovery -eq 'archive'){return '该任务已移除。'}
        if($Recovery -in 'check','register' -and $TaskHash -in $config.ignoreHashes){Fail '[RECOVERY] 此任务已列入忽略清单。'}
        $result=$null
        if($history.Contains($identity) -and $Recovery -in 'archive','remove'){$result=$history[$identity]}
        if(!$result){
            $argsPy=@('-B',(Join-Path $runtimeRoot 'manual_recovery.py'),$Recovery,$Provider,$TaskHash,$TaskKey,[string]$LibraryId,[string]$MediaPath,[string]$ExpectedHash)
            if($Recovery -in 'archive','remove','folder','library','picker'){
                $result=Invoke-Native (Get-Command python.exe).Source $argsPy 3600 | ConvertFrom-Json -AsHashtable
            } else {
                $result=Invoke-AvbdRecoveryStep $TaskKey $TaskHash ('recovery-'+$Recovery) {Invoke-Native (Get-Command python.exe).Source $argsPy 3600 | ConvertFrom-Json -AsHashtable}
            }
            if($result.error){Fail "[RECOVERY] $($result.error)"}
        }
        if($Recovery -eq 'picker'){return ($result | ConvertTo-Json -Depth 10 -Compress)}
        if($Recovery -in 'folder','library'){return $result.message}
        if($Recovery -eq 'emby'){
            if($result.message){return $result.message}
            if(!$result.targets.Count){return '尚无已核实的正式库硬链接，未提交 Emby 刷新。'}
            foreach($p in $result.targets){
                $journal=(Read-State (Join-Path $stateRoot 'download-intake.json')) ?? @{}
                $owners=@($journal.Values | Where-Object target -eq $p)
                if($owners.Count -eq 1){
                    $owner=$owners[0]
                    [void](Invoke-AvbdRecordStep $owner 'queue-refresh' {
                        Add-LibraryRefresh $p @() '' $true '' $owner.key (Get-AvbdTaskGeneration $owner)
                    })
                } elseif(!$owners.Count){[void](Add-LibraryRefresh $p @() '' $true)}
                else {Fail '[CANCEL] 刷新归属不唯一，未提交新的刷新。'}
            }
            return '已登记正式路径的 Emby 刷新，等待索引确认。'
        }
        $journalPath=Join-Path $stateRoot 'download-intake.json'
        $checksPath=Join-Path $stateRoot 'manual-recovery-checks.json'
        $checks=(Read-State $checksPath) ?? @{}
        $now=[DateTimeOffset]::UtcNow
        $intakeLock=Enter-ProjectLock 'download-intake' 12
        try {
            $journal=(Read-State $journalPath) ?? @{}
            if($Recovery -in 'archive','remove'){
                $history=(Read-State $historyPath) ?? @{}
                $keys=@($journal.Keys | Where-Object { $_ -like "$TaskHash-*" -and (Get-IntakeProvider $journal[$_]) -eq $Provider })
                if(@($keys | Where-Object {$journal[$_].stage -in 'refresh','scrape','organize','publish'}).Count){Fail '[RECOVERY] 此任务正在写入媒体处理结果，请完成后再操作。'}
                $history[$identity]=@{action=$Recovery;hash=$TaskHash;provider=@{th='迅雷';local='本地文件'}[$Provider];task=$result.task;name=$result.name;at=$now.ToString('o')}
                Save-State $historyPath $history
                foreach($k in $keys){if($Recovery -eq 'remove'){$journal.Remove($k)}else{$journal[$k].stage='archived-user'}}
                if($keys.Count){Save-State $journalPath $journal}
                return $(if($Recovery -eq 'archive'){'已归档至「历史与已取消」。'}else{'已移除控制中心任务记录，视频文件保留。'})
            }
            if($Recovery -eq 'organize'){
                $row=$journal[$TaskKey]
                if($result.active -or ($row -and $row.stage -notin 'done','error')){return '已有处理任务进行中。'}
                if(!$result.metadata){
                    if($result.targets.Count){return '尚无可整理元数据，正式片库硬链接已核实。'}
                    if(!$row -or !(Confirm-IntakeCompletion $row)){Fail '[RECOVERY] 缺少完整性证明。'}
                    $row.stage='reprocess';Save-State $journalPath $journal
                    return '已进入正常核验与入库流程。'
                }
                if($result.library -ne $config.libraryId){Fail '[RECOVERY] 仅能整理正式 DOWNLOAD 媒体。'}
                if($row -and $row.organized -gt 0 -and $result.targets.Count){return '已整理，正式片库硬链接已核实。'}
                $mark=$checks["organize:$($result.media)"]
                if($mark -and ($now-[DateTimeOffset]::Parse($mark.at)).TotalSeconds -lt 60){return '已请求整理，等待任务结果。'}
                [void](Invoke-AvbdRecoveryStep $TaskKey $TaskHash 'amane-identity' {Assert-AmaneInstance})
                $checks["organize:$($result.media)"]=@{at=$now.ToString('o')};Save-State $checksPath $checks
                $task=Invoke-AvbdRecoveryStep $TaskKey $TaskHash 'amane-organize' {Get-Amane 'tasks' POST @{type='organize';library_id=$config.libraryId;media_file_ids=@($result.media)}}
                if(!$task.id){Fail '[RECOVERY] 尚未取得 Amane 整理任务编号。'}
                if($row){$row.stage='organize';$row.organizeId=$task.id;$row.deadline=$now.AddMinutes(4).ToString('o');Save-State $journalPath $journal}
                return "Amane 已接收整理任务 $($task.id)。"
            }
            if($Recovery -eq 'scrape'){
                $id=$result.media
                $row=@($journal.Values | Where-Object mediaId -eq $id)
                if($row.Count -gt 1){Fail '[RECOVERY] 多份登记关联同一媒体，请核对后重试。'}
                if($row.Count -and $row[0].stage -notin 'done','error'){return '已有处理任务进行中。'}
                $marker=$checks["scrape:$id"]
                if($result.status -in 'pending','queued','running'){return "Amane 已有刮削任务 $($result.last)。"}
                if($marker -and ($now-[DateTimeOffset]::Parse($marker.at)).TotalSeconds -lt 60){return '刚刚已请求刮削，请在任务详情查看结果。'}
                [void](Invoke-AvbdRecoveryStep $TaskKey $TaskHash 'amane-identity' {Assert-AmaneInstance})
                $checks["scrape:$id"]=@{at=$now.ToString('o')}
                Save-State $checksPath $checks
                $task=Invoke-AvbdRecoveryStep $TaskKey $TaskHash 'amane-scrape' {Get-Amane 'tasks' POST @{type='scrape';media_id=$id;use_cache=@('trans')}}
                if(!$task.id){Fail '[RECOVERY] 未取得刮削任务编号，请先核对 Amane 任务。'}
                if($row.Count){
                    $row[0].scrapeId=$task.id
                    $row[0].stage='scrape'
                    $row[0].deadline=$now.AddMinutes(4).ToString('o')
                    Save-State $journalPath $journal
                }
                return "Amane 已接收刮削任务 $($task.id)。"
            }
            $proofPath=Join-Path $stateRoot 'native-completion.json'
            $proofs=(Read-State $proofPath) ?? @{}
            $blocked=@(Get-ChildItem -LiteralPath $stateRoot -Filter 'confirmed-library-removal-*.json' | ForEach-Object {(Read-State $_.FullName).key})
            $added=0
            if($result.rows.Count){
                $probe=Join-Path $stateRoot ('recovery-'+[guid]::NewGuid().ToString('N')+'.json')
                try{
                    Save-State $probe @($result.rows)
                    $fresh=Invoke-AvbdRecoveryStep $TaskKey $TaskHash 'recovery-members' {Invoke-Native (Get-Command python.exe).Source @('-B',(Join-Path $runtimeRoot 'manual_recovery.py'),'--new-members',$probe) 20 | ConvertFrom-Json -AsHashtable}
                    if($fresh.error){Fail "[RECOVERY] $($fresh.error)"}
                }finally{[IO.File]::Delete($probe)}
            }
            foreach($r in $result.rows){
                Assert-AvbdDownloadAdmission $r
                $old=$journal[$r.key]
                $replacement=[bool]($old -and (Test-AvbdNewDownloadCandidate $r $journal))
                if($old -and $Recovery -in 'register','check' -and $r.userDecision -eq 'main' -and
                    $old.source -eq $r.source -and (!$old.downloadInstanceKey -or
                    ($old.downloadInstanceKey -ceq $r.downloadInstanceKey -and $old.downloadInstanceGeneration -ceq $r.downloadInstanceGeneration))){
                    if(Test-AvbdTaskCancelled $r.key (Get-AvbdTaskGeneration $old)){continue}
                    $old.userDecision='main'
                    if($old.stage -in 'review','excluded','error','reprocess'){$old.stage='reprocess'}
                    $old.outcome='主片已确认，正在核实'
                    $added++;continue
                }
                $generation=if ($old) {Get-AvbdTaskGeneration $old} else {'legacy-1'}
                if(!$replacement -and (Test-AvbdTaskCancelled $r.key $generation)){continue}
                if($r.key -in $blocked){continue}
                if($replacement){Register-AvbdNewDownloadMember $r $journal}
                elseif($old -and $old.stage -eq 'error'){
                    if($old.source -ne $r.source -and [IO.File]::Exists($old.source)){
                        if((Invoke-IntakeLink $old.source $r.source 'check') -ne 'same'){continue}
                    }
                    if($old.target -and [IO.File]::Exists($old.target) -and (Invoke-IntakeLink $r.source $old.target 'check') -ne 'same'){continue}
                    foreach($field in 'userDecision','decisions','decisionUtc'){if($old[$field]){$r[$field]=$old[$field]}}
                }elseif($r.key -notin $fresh['keys']){continue}
                if(!$replacement){Set-AvbdProducedTaskGeneration $r $old}
                if($r.provider -in 'native-thunder','local-file'){
                    $r.fileTime=[long]116444736000000000+[long][decimal]::Floor(([decimal]$r.mtime)/100)
                    $proofs[$r.key]=$r
                    Save-State $proofPath $proofs
                }
                # Re-enter the existing completion check and main-video selection under its normal key.
                $r.stage='reprocess'
                $journal[$r.key]=$r
                $added++
            }
            if($added){Save-State $journalPath $journal}
            $msg=$result.message
            if($result.rows.Count){$msg+="；新增待处理 $added 项。"}
            $checks["${Provider}:$TaskHash"]=@{at=$now.ToLocalTime().ToString('yyyy-MM-dd HH:mm:ss');message=$msg}
            Save-State $checksPath $checks
            return $msg
        } finally {$intakeLock.Dispose()}
    } finally {$lock.Dispose()}
}
