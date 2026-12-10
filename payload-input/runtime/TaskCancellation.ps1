# AVBD task cancellation authority. Only AVBD state is read or written here.
function Get-AvbdDownloadInstance([string]$Key,[switch]$Optional) {
    $item=Invoke-Native (Get-Command python.exe).Source @('-B',(Join-Path $runtimeRoot 'download_instance.py'),'identity',$Key) 12 | ConvertFrom-Json -AsHashtable
    if ($item.error) {if ($Optional) {return $null};Fail "[CANCEL] $($item.error)"}
    return $item
}

function Set-AvbdDownloadBinding($Record) {
    if ($Record.downloadInstanceKey -or (Get-IntakeProvider $Record) -ne 'th') {return}
    $item=Get-AvbdDownloadInstance $Record.hash -Optional
    if (!$item) {return}
    if ($Record.hostJob -and [string]$Record.hostJob -notin @([string]$item.hostJob,[string]$item.jobId)) {
        Fail '[CANCEL] 入库成员与下载实例归属不符。'
    }
    $Record.downloadInstanceKey=$item.key
    $Record.downloadInstanceGeneration=$item.taskGeneration
}

function Assert-AvbdDownloadAdmission($Record) {
    # Called while holding download-intake; cancellation uses this same lock first.
    if (!$Record.downloadInstanceKey) {Set-AvbdDownloadBinding $Record}
    if ($Record.downloadInstanceKey) {
        $parent=Get-AvbdTaskCancellation $Record.downloadInstanceKey $Record.downloadInstanceGeneration
        if ($parent.requestedUtc) {Fail '[CANCEL] 此下载实例已取消归档，未建立新的入库成员。'}
    }
}

function Test-AvbdNewDownloadCandidate($Candidate,$Records) {
    Set-AvbdDownloadBinding $Candidate
    if ($Candidate.downloadInstanceKey -and (Test-AvbdTaskCancelled $Candidate.downloadInstanceKey $Candidate.downloadInstanceGeneration)) {return $false}
    $old=$Records[$Candidate.key]
    if (!$old) {return $true}
    if ($old.stage -eq 'done' -or !$Candidate.downloadInstanceKey -or !$old.downloadInstanceKey) {return $false}
    if ($Candidate.downloadInstanceKey -ceq $old.downloadInstanceKey -and $Candidate.downloadInstanceGeneration -ceq $old.downloadInstanceGeneration) {return $false}
    # Reusing a member slot is allowed only for a distinctly submitted instance
    # after the old instance has durable cancellation intent. Its full preimage
    # stays in the immutable generation-specific cancellation record.
    $cancel=Get-AvbdTaskCancellation $old.key (Get-AvbdTaskGeneration $old)
    return [bool]($cancel.requestedUtc -and $cancel.status -eq 'CANCELLED' -and !$cancel.active.Count -and !$cancel.uncertain)
}

function Register-AvbdNewDownloadMember($Record,$Records) {
    Assert-AvbdDownloadAdmission $Record
    $old=$Records[$Record.key]
    if ($old) {
        if (!(Test-AvbdNewDownloadCandidate $Record $Records)) {Fail '[CANCEL] 已有成员槽位不允许被此实例替换。'}
        $guard=Enter-ProjectLock 'task-cancellations' 5
        try {
            $data=Read-AvbdCancellationState;$identity=Get-AvbdCancellationKey $old.key (Get-AvbdTaskGeneration $old)
            $archived=$data.tasks[$identity]
            if (!$archived) {Fail '[CANCEL] 缺少旧成员取消证据，未替换。'}
            if (!$archived.archivedMember) {$archived.archivedMember=$old}
            Save-State (Join-Path $stateRoot 'task-cancellations.json') $data
        } finally {$guard.Dispose()}
    }
    Set-AvbdProducedTaskGeneration $Record
    $Records[$Record.key]=$Record
}

function Get-AvbdDownloadCancellationProjection([string]$Key,[string]$Generation) {
    $record=Get-AvbdTaskCancellation $Key $Generation
    if (!$record) {return Get-AvbdCancellationResult @{key=$Key;generation=$Generation;active=@{};steps=@();recordExists=$false;taskExists=$false;external='UNKNOWN';status='UNCONFIRMED'}}
    $states=@();$active=$record.active;$uncertain=[bool]$record.uncertain
    foreach ($child in $record.members) {
        $view=Get-AvbdTaskCancellation $child.key $child.generation
        if (!$view -or !(Test-AvbdCancellationIntent $view $child.key $child.generation)) {$uncertain=$true;continue}
        $states+= $view.status
        foreach($token in $view.active.Keys){$active[$token]=$view.active[$token]}
        if ($view.uncertain -or $view.status -eq 'UNKNOWN') {$uncertain=$true}
    }
    $record.active=$active
    $record.status=if($uncertain){'UNKNOWN'}elseif($active.Count -or $states -contains 'STOPPING'){'STOPPING'}else{'CANCELLED'}
    return Get-AvbdCancellationResult $record
}

function Request-AvbdDownloadCancellation([string]$Key,[string]$CommandId,[string]$Generation) {
    [void](Get-AvbdCancellationKey $Key $Generation)
    if ($CommandId -notmatch '^[a-zA-Z0-9-]{1,100}$') {Fail '[CANCEL] 命令关联 ID 无效。'}
    # Fixed ordering shared with member creation. Never acquire intake under cancellation lock.
    $intake=Enter-ProjectLock 'download-intake' 12
    try {
        $existing=Get-AvbdTaskCancellation $Key $Generation
        if ($existing.requestedUtc) {return Get-AvbdDownloadCancellationProjection $Key $Generation}
        $instance=Get-AvbdDownloadInstance $Key
        if ($instance.taskGeneration -cne $Generation) {Fail '[CANCEL] 下载实例代次发生变化。'}
        $journal=(Read-State (Join-Path $stateRoot 'download-intake.json')) ?? @{}
        $members=@($journal.Values | Where-Object {
            $_.downloadInstanceKey -ceq $Key -and $_.downloadInstanceGeneration -ceq $Generation -or
            (!$_.downloadInstanceKey -and $_.hash -ceq $instance.hash -and (Get-IntakeProvider $_) -eq 'th' -and
             [string]$_.hostJob -in @([string]$instance.hostJob,[string]$instance.jobId))
        })
        $guard=Enter-ProjectLock 'task-cancellations' 5
        try {
            $data=Read-AvbdCancellationState;$identity="$Key/$Generation"
            if ($members.Count -and @($members | Where-Object stage -ne 'done').Count -eq 0) {
                return Get-AvbdCancellationResult @{key=$Key;generation=$Generation;status='ALREADY_COMPLETED';completionVerified=$true;active=@{};steps=@();external='SUBMITTED'}
            }
            $record=@{key=$Key;generation=$Generation;operation=$CommandId;requestedUtc=[DateTimeOffset]::UtcNow.ToString('o');
                status='CANCELLED';active=@{};steps=@();external='NOT_SUBMITTED';externalEvidenceVersion=1;
                downloadInstance=$instance;members=@()}
            if ($data.tasks[$identity]) {
                foreach($field in 'active','steps','receipts','uncertain','externalUncertain','external','externalEvidenceVersion') {
                    if ($data.tasks[$identity].Contains($field)) {$record[$field]=$data.tasks[$identity][$field]}
                }
            }
            foreach($member in $members) {
                if ($member.stage -eq 'done') {continue}
                $gen=Get-AvbdTaskGeneration $member;$childKey="$($member.key)/$gen"
                $child=$data.tasks[$childKey]
                if (!$child) {$child=@{key=$member.key;generation=$gen;active=@{};steps=@()}}
                if ($child.requestedUtc -and !(Test-AvbdCancellationIntent $child $member.key $gen)) {Fail '[CANCEL] 已有取消记录损坏。'}
                $child.requestedUtc=$record.requestedUtc;$child.operation=$CommandId
                Update-AvbdExternalState $child $member
                $child.status=if($child.active.Count){'STOPPING'}elseif($child.uncertain){'UNKNOWN'}else{'CANCELLED'}
                if ($child.external -ne 'NOT_SUBMITTED') {$record.external=$child.external}
                $data.tasks[$childKey]=$child
                $record.members+=@{key=$member.key;generation=$gen}
            }
            $data.tasks[$identity]=$record
            if ($record.active.Count -or @($record.members | Where-Object {$data.tasks["$($_.key)/$($_.generation)"].status -eq 'STOPPING'}).Count) {$record.status='STOPPING'}
            if ($record.uncertain -or @($record.members | Where-Object {$data.tasks["$($_.key)/$($_.generation)"].status -eq 'UNKNOWN'}).Count) {$record.status='UNKNOWN'}
            # Single atomic write publishes parent and child intents together.
            Save-State (Join-Path $stateRoot 'task-cancellations.json') $data
        } finally {$guard.Dispose()}
        return Get-AvbdDownloadCancellationProjection $Key $Generation
    } finally {$intake.Dispose()}
}

function Get-AvbdTaskGeneration($Record) {
    if ($Record.taskGeneration) { return [string]$Record.taskGeneration }
    if ($Record -and ($Record.Contains('taskGeneration') -or $Record.taskSchemaVersion -ge 2 -or $Record.generationRequired)) {
        Fail '[CANCEL] 新任务缺少有效 Task Generation，已拒绝使用旧版本身份。'
    }
    # The frozen pre-generation journal schema has no generation field or schema-v2 marker.
    return 'legacy-1'
}

function Set-AvbdProducedTaskGeneration($Record,$Existing=$null) {
    if ($Existing) {
        # Reprocessing the same queue instance must never manufacture a new cancellation identity.
        $Record.taskGeneration=Get-AvbdTaskGeneration $Existing
        $Record.taskSchemaVersion=if ($Existing.taskSchemaVersion) {$Existing.taskSchemaVersion} else {1}
        $Record.generationOrigin=if (!$Existing.Contains('taskGeneration')) {'legacy-schema-v1'} else {$Existing.generationOrigin}
    } else {
        $Record.taskSchemaVersion=2
        $Record.taskGeneration=[Guid]::NewGuid().ToString('N')
        $Record.generationOrigin='producer-v2'
    }
}

function Update-AvbdExternalState($Record,$Task=$null) {
    $known=[bool]($Task.refreshId -or $Task.scrapeId -or $Task.organizeId)
    $unknown=[bool]$Record.externalUncertain
    foreach ($step in $Record.active.Values) {
        if ($step.step -in 'amane-scan','amane-scrape','amane-organize' -and $step.externalPhase -ne 'ADMITTED') {$unknown=$true}
    }
    foreach ($receipt in $Record.receipts.Values) {if ($receipt.id) {$known=$true}}
    foreach ($step in $Record.steps) {
        if ($step.externalPhase -eq 'RECEIPT_PERSISTED') {$known=$true}
    }
    if ($Record.external -eq 'SUBMITTED') {$known=$true}
    # An old UNKNOWN without phase evidence cannot safely be downgraded after restart.
    if (!$Record.Contains('externalEvidenceVersion') -and $Record.external -eq 'UNKNOWN') {$unknown=$true;$Record.externalUncertain=$true}
    if ($Task.scanAttemptUtc -and !$known -and !$Record.externalEvidenceVersion) {$unknown=$true;$Record.externalUncertain=$true}
    $Record.external=if ($unknown) {'UNKNOWN'} elseif ($known) {'SUBMITTED'} else {'NOT_SUBMITTED'}
    $Record.externalEvidenceVersion=1
}

function Start-AvbdExternalSubmission($Lease) {
    $guard=Enter-ProjectLock 'task-cancellations' 5
    try {
        $data=Read-AvbdCancellationState;$record=$data.tasks[$Lease.identity]
        if ($record.requestedUtc) {Fail '[CANCEL] POST 尚未开始，已阻止外部提交。'}
        $step=$record.active[$Lease.token]
        if (!$step) {Fail '[CANCEL] 外部提交许可无法核验。'}
        $step.externalPhase='POST_IN_FLIGHT';$step.postStartedUtc=[DateTimeOffset]::UtcNow.ToString('o')
        Update-AvbdExternalState $record
        Save-State (Join-Path $stateRoot 'task-cancellations.json') $data
    } finally {$guard.Dispose()}
}

function Read-AvbdCancellationState {
    $path=Join-Path $stateRoot 'task-cancellations.json'
    $data=$null
    if ([IO.File]::Exists($path)) {
        $stream=[IO.File]::Open($path,'Open','Read',([IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete))
        $reader=[IO.StreamReader]::new($stream)
        try {$raw=$reader.ReadToEnd()} finally {$reader.Dispose()}
        $data=$raw | ConvertFrom-Json -AsHashtable -Depth 20
        # Preserve the actual intent string: JSON date conversion may normalize invalid input.
        $document=[Text.Json.JsonDocument]::Parse($raw)
        try {
            foreach ($task in $document.RootElement.GetProperty('tasks').EnumerateObject()) {
                $stamp=[Text.Json.JsonElement]::new()
                if ($task.Value.ValueKind -eq [Text.Json.JsonValueKind]::Object -and
                    $task.Value.TryGetProperty('requestedUtc',[ref]$stamp) -and $stamp.ValueKind -eq [Text.Json.JsonValueKind]::String) {
                    $data.tasks[$task.Name].requestedUtc=$stamp.GetString()
                }
            }
        } finally {$document.Dispose()}
    }
    if (!$data) { return @{schemaVersion=1;tasks=@{}} }
    if ($data.schemaVersion -ne 1 -or $data.tasks -isnot [Collections.IDictionary]) {
        Fail '[CANCEL] 取消状态无法核验，已停止后续处理。'
    }
    return $data
}

function Get-AvbdCancellationKey([string]$Key,[string]$Generation='legacy-1') {
    if ($Key -notmatch '^(?:[a-f0-9]{40,64}-[0-9]+|download-[a-f0-9]{32})$' -or $Generation -notmatch '^[a-zA-Z0-9-]{1,64}$') {
        Fail '[CANCEL] AVBD 任务身份无效。'
    }
    return "$Key/$Generation"
}

function Test-AvbdCancellationIntent($Record,[string]$Key,[string]$Generation) {
    if (!$Record -or $Record.key -isnot [string] -or $Record.generation -isnot [string] -or
        $Record.key -cne $Key -or $Record.generation -cne $Generation -or !$Record.requestedUtc) {return $false}
    $stamp=$Record.requestedUtc
    if ($stamp -is [DateTime]) {
        if ($stamp.Kind -eq [DateTimeKind]::Unspecified) {return $false}
        $stamp=$stamp.ToString('o')
    } elseif ($stamp -is [DateTimeOffset]) {$stamp=$stamp.ToString('o')}
    if ($stamp -isnot [string] -or $stamp -cnotmatch '\A[0-9]{4}-[0-9]{2}-[0-9]{2}T(?<hh>[0-9]{2}):(?<mm>[0-9]{2}):(?<ss>[0-9]{2})(\.[0-9]{1,7})?(Z|[+-](?<oh>[0-9]{2}):(?<om>[0-9]{2}))\z') {return $false}
    if ([int]$Matches.hh -gt 23 -or [int]$Matches.mm -gt 59 -or [int]$Matches.ss -gt 59) {return $false}
    if ($Matches.oh -and ([int]$Matches.om -gt 59 -or [int]$Matches.oh -gt 14 -or
        ([int]$Matches.oh -eq 14 -and [int]$Matches.om -ne 0))) {return $false}
    $parsed=[DateTimeOffset]::MinValue
    return [DateTimeOffset]::TryParse($stamp,[Globalization.CultureInfo]::InvariantCulture,[Globalization.DateTimeStyles]::None,[ref]$parsed)
}

function Get-AvbdTaskCancellation([string]$Key,[string]$Generation='legacy-1') {
    $identity=Get-AvbdCancellationKey $Key $Generation
    $guard=Enter-ProjectLock 'task-cancellations' 5
    try {
        $data=Read-AvbdCancellationState
        $record=$data.tasks[$identity]
        if ($record -and ($record.key -cne $Key -or $record.generation -cne $Generation)) {
            Fail '[CANCEL] 取消状态记录身份不一致，无法确认取消意图。'
        }
        if ((Test-AvbdCancellationIntent $record $Key $Generation) -and $record.active.Count) {
            foreach ($step in $record.active.Values) {
                $owner=Get-Process -Id $step.pid -ErrorAction SilentlyContinue
                $startTicks=if ($step.ownerStartTicks) {[long]$step.ownerStartTicks}
                    else {([DateTimeOffset]$step.ownerStart).UtcTicks}
                if (!$owner -or $owner.StartTime.ToUniversalTime().Ticks -ne $startTicks) {
                    $record.status='UNKNOWN'
                    $record.uncertain=$true
                    Update-AvbdExternalState $record
                    Save-State (Join-Path $stateRoot 'task-cancellations.json') $data
                    break
                }
            }
        }
        return $record
    } finally {$guard.Dispose()}
}

function Test-AvbdTaskCancelled([string]$Key,[string]$Generation='legacy-1') {
    $record=Get-AvbdTaskCancellation $Key $Generation
    if ($record.requestedUtc) {return $true}
    if ($Key -like 'download-*') {return $false}
    $journal=Read-State (Join-Path $stateRoot 'download-intake.json')
    $parent=$journal[$Key]
    if ($parent.downloadInstanceKey) {
        return [bool](Get-AvbdTaskCancellation $parent.downloadInstanceKey $parent.downloadInstanceGeneration).requestedUtc
    }
    return $false
}

function Assert-AvbdTaskNotCancelled([string]$Key,[string]$Generation='legacy-1') {
    if (Test-AvbdTaskCancelled $Key $Generation) { Fail '[CANCEL] 此 AVBD 任务已请求取消，普通重试不会恢复。' }
}

function Get-AvbdCancellationResult($Record) {
    $persisted=Test-AvbdCancellationIntent $Record $Record.key $Record.generation
    if (!$persisted -and $Record.status -ne 'ALREADY_COMPLETED') {
        return @{key=$Record.key;generation=$Record.generation;requestPersisted=$false;requestedUtc=$null;
            recordExists=[bool]$Record.recordExists;taskExists=[bool]$Record.taskExists;status='UNCONFIRMED';external=$Record.external;
            completedSteps=@($Record.steps | Where-Object success | ForEach-Object step);
            activeSteps=@($Record.active.Values | ForEach-Object step);
            message='取消请求未得到确认，该任务可能仍在处理。'}
    }
    $external=$Record.external
    $notice=switch ($external) {
        'SUBMITTED' {'已提交给 Amane 的工作可能继续运行。'}
        'NOT_SUBMITTED' {'AVBD 不会再提交后续处理。'}
        default {'Amane 接收状态未知，AVBD 不会重复提交或发送取消。'}
    }
    $text=switch ($Record.status) {
        'CANCELLED' {'AVBD 任务已取消。'}
        'STOPPING' {'取消请求已记录，正在等待当前步骤安全结束。'}
        'ALREADY_COMPLETED' {'任务已完成，无需取消。保留原完成结果。'}
        default {'取消请求已记录，步骤结果尚需核实。'}
    }
    $completed=@($Record.steps | Where-Object success | ForEach-Object step)
    $active=@($Record.active.Values | ForEach-Object step)
    if (@($completed | Where-Object {$_ -in 'publish-link','stage-link','publish-nfo'}).Count) {
        $text+=if ($Record.status -eq 'ALREADY_COMPLETED') {'已有文件处理步骤已完成，保留原完成结果。'}
            else {'部分已经开始的文件处理步骤已完成，AVBD 不会继续执行后续步骤。'}
    }
    if ($Record.uncertain -or $Record.status -eq 'UNKNOWN') {
        $text+='部分步骤结果尚未确认，系统不会重复执行可能已经发生的外部操作。'
    }
    return @{key=$Record.key;generation=$Record.generation;status=$Record.status;
        requestPersisted=$persisted;requestedUtc=$(if($persisted){$Record.requestedUtc}else{$null});
        completionVerified=[bool]$Record.completionVerified;
        recordExists=$(if($Record.Contains('recordExists')){[bool]$Record.recordExists}else{$persisted});
        taskExists=$(if($Record.Contains('taskExists')){[bool]$Record.taskExists}else{[bool]$Record.key});
        operation=$Record.operation;external=$external;completedSteps=$completed;activeSteps=$active;
        message="$text$notice 取消只停止 AVBD 后续处理，不会停止迅雷下载，也不会主动删除原始下载文件或修改迅雷历史。已经开始且无法安全中断的步骤可能完成；已发生的操作不会主动撤销。"}
}

function Get-AvbdCancellationProjection([string]$Key,[string]$Generation='legacy-1') {
    if ($Key -like 'download-*') {return Get-AvbdDownloadCancellationProjection $Key $Generation}
    $record=Get-AvbdTaskCancellation $Key $Generation
    $journal=Read-State (Join-Path $stateRoot 'download-intake.json')
    $task=$journal[$Key]
    $exists=$task -and $task.key -ceq $Key -and (Get-AvbdTaskGeneration $task) -ceq $Generation
    $view=@{key=$Key;generation=$Generation;active=@{};steps=@();external='UNKNOWN'}
    if ($record) {foreach($field in $record.Keys){$view[$field]=$record[$field]}}
    $view.recordExists=[bool]$record;$view.taskExists=[bool]($exists -or $record)
    $view.completionVerified=$false
    if (!(Test-AvbdCancellationIntent $record $Key $Generation)) {$view.status='UNCONFIRMED'}
    elseif ($view.status -notin 'CANCELLED','STOPPING','UNKNOWN') {$view.status='UNKNOWN'}
    if (!$record.requestedUtc -and $exists -and $task.stage -eq 'done' -and !$record.active.Count) {
        $view.status='ALREADY_COMPLETED';$view.completionVerified=$true;Update-AvbdExternalState $view $task
    }
    return Get-AvbdCancellationResult $view
}

function Request-AvbdTaskCancellation([string]$Key,[string]$CommandId,[string]$Generation='legacy-1') {
    if ($Key -like 'download-*') {return Request-AvbdDownloadCancellation $Key $CommandId $Generation}
    $identity=Get-AvbdCancellationKey $Key $Generation
    if ($CommandId -notmatch '^[a-zA-Z0-9-]{1,100}$') {Fail '[CANCEL] 命令关联 ID 无效。'}
    $guard=Enter-ProjectLock 'task-cancellations' 5
    try {
        $data=Read-AvbdCancellationState
        $record=$data.tasks[$identity]
        if ($record -and ($record.key -cne $Key -or $record.generation -cne $Generation -or
                ($record.requestedUtc -and !(Test-AvbdCancellationIntent $record $Key $Generation)))) {
            Fail '[CANCEL] 取消记录损坏，未补写取消意图。'
        }
        if ($record.requestedUtc) { Update-AvbdExternalState $record; Save-State (Join-Path $stateRoot 'task-cancellations.json') $data; return Get-AvbdCancellationResult $record }
        $journal=Read-State (Join-Path $stateRoot 'download-intake.json')
        $task=$journal[$Key]
        if (!$task -or $task.key -ne $Key -or (Get-AvbdTaskGeneration $task) -ne $Generation) {
            Fail '[CANCEL] 尚无匹配的 AVBD 处理任务，未操作下载器。'
        }
        if (!$record) { $record=@{key=$Key;generation=$Generation;active=@{};steps=@()} }
        if (!$record.active.Count -and $task.stage -eq 'done') {
            $completed=@{};foreach ($field in $record.Keys) {$completed[$field]=$record[$field]}
            $completed.status='ALREADY_COMPLETED'
            $completed.completionVerified=$true
            Update-AvbdExternalState $completed $task
            return Get-AvbdCancellationResult $completed
        }
        $record.operation=$CommandId
        if (!$record.archivedMember) {$record.archivedMember=$task}
        $record.requestedUtc=[DateTimeOffset]::UtcNow.ToString('o')
        Update-AvbdExternalState $record $task
        $record.status=if ($record.active.Count) {'STOPPING'} elseif ($record.uncertain) {'UNKNOWN'} else {'CANCELLED'}
        $data.tasks[$identity]=$record
        Save-State (Join-Path $stateRoot 'task-cancellations.json') $data
        return Get-AvbdCancellationResult $record
    } finally {$guard.Dispose()}
}

function Enter-AvbdTaskStep([string]$Key,[string]$Step,[string]$Generation='legacy-1') {
    $identity=Get-AvbdCancellationKey $Key $Generation
    $guard=Enter-ProjectLock 'task-cancellations' 5
    try {
        $data=Read-AvbdCancellationState
        $journal=Read-State (Join-Path $stateRoot 'download-intake.json')
        $parent=$journal[$Key]
        if ($parent.downloadInstanceKey -and $data.tasks["$($parent.downloadInstanceKey)/$($parent.downloadInstanceGeneration)"].requestedUtc) {
            Fail '[CANCEL] 下载实例已取消归档，已阻止后续步骤。'
        }
        $record=$data.tasks[$identity]
        if ($record.requestedUtc) {Fail '[CANCEL] 已拒绝取消任务的后续步骤。'}
        if ($record.uncertain) {Fail '[CANCEL] 上一步结果未知，停止重复提交。'}
        if (!$record) {$record=@{key=$Key;generation=$Generation;active=@{};steps=@()}}
        if ($Step -in 'amane-scan','amane-scrape','amane-organize' -and $record.receipts -and $record.receipts.Contains($Step)) {
            $journal=Read-State (Join-Path $stateRoot 'download-intake.json')
            $field=@{'amane-scan'='refreshId';'amane-scrape'='scrapeId';'amane-organize'='organizeId'}[$Step]
            if ($record.receipts[$Step].id -and $journal[$Key][$field] -eq $record.receipts[$Step].id) {
                # This receipt was durably accounted for. A later allowed attempt may submit anew.
                $record.receipts.Remove($Step)
            } else { return @{replay=$true;result=$record.receipts[$Step]} }
        }
        # A previous process may have committed an external effect before losing its receipt.
        if ($record.active.Count) {Fail '[CANCEL] 任务已有未归账步骤，停止重复执行。'}
        $token=[Guid]::NewGuid().ToString('N')
        $record.active[$token]=@{step=$Step;pid=$PID;ownerStart=(Get-Process -Id $PID).StartTime.ToUniversalTime().ToString('o');
            ownerStartTicks=(Get-Process -Id $PID).StartTime.ToUniversalTime().Ticks;
            admittedUtc=[DateTimeOffset]::UtcNow.ToString('o');operation=$script:operation}
        if ($Step -in 'amane-scan','amane-scrape','amane-organize') {
            $record.active[$token].externalPhase='ADMITTED'
        }
        $data.tasks[$identity]=$record
        Save-State (Join-Path $stateRoot 'task-cancellations.json') $data
        return @{identity=$identity;token=$token;key=$Key;generation=$Generation}
    } finally {$guard.Dispose()}
}

function Exit-AvbdTaskStep($Lease,[bool]$Succeeded,$Result=$null) {
    $guard=Enter-ProjectLock 'task-cancellations' 5
    try {
        $data=Read-AvbdCancellationState
        $record=$data.tasks[$Lease.identity]
        $step=$record.active[$Lease.token]
        if (!$step) {Fail '[CANCEL] 步骤许可无法核验。'}
        $isPost=$step.step -in 'amane-scan','amane-scrape','amane-organize'
        $validReceipt=$isPost -and $Succeeded -and ((($Result.id -is [string]) -and ![string]::IsNullOrWhiteSpace($Result.id)) -or
            (($Result.id -is [ValueType]) -and $Result.id -isnot [bool] -and "$($Result.id)" -match '^[1-9][0-9]*$'))
        $phase=if ($validReceipt) {'RECEIPT_PERSISTED'} elseif ($isPost -and $step.externalPhase -ne 'ADMITTED') {'UNKNOWN'} else {$step.externalPhase}
        $record.steps=@($record.steps)+@(@{token=$Lease.token;step=$step.step;success=$Succeeded;
            externalPhase=$phase;receiptId=$(if($validReceipt){$Result.id}else{$null});completedUtc=[DateTimeOffset]::UtcNow.ToString('o')})
        $record.active.Remove($Lease.token)
        if ($validReceipt) {
            if (!$record.receipts) {$record.receipts=@{}}
            $record.receipts[$step.step]=$Result
        }
        if ($isPost -and !$validReceipt -and $step.externalPhase -ne 'ADMITTED') {
            $record.externalUncertain=$true;$record.uncertain=$true
        }
        if (!$Succeeded -and (($isPost -and $step.externalPhase -ne 'ADMITTED') -or
                $step.step -in 'publish-link','stage-link','publish-nfo','refresh-api','refresh-scan','refresh-monitor','refresh-title')) {
            # A failed response does not prove that an admitted external effect did not run.
            $record.uncertain=$true
        }
        if ($record.requestedUtc) {
            $record.status=if ($record.uncertain) {'UNKNOWN'} else {'CANCELLED'}
        }
        Update-AvbdExternalState $record
        $data.tasks[$Lease.identity]=$record
        Save-State (Join-Path $stateRoot 'task-cancellations.json') $data
    } finally {$guard.Dispose()}
}

function Invoke-AvbdTaskStep([string]$Key,[string]$Step,[scriptblock]$Work,[string]$Generation='legacy-1') {
    $lease=Enter-AvbdTaskStep $Key $Step $Generation
    if ($lease.replay) { return $lease.result }
    $ok=$false
    $value=$null
    try {
        if ($Step -in 'amane-scan','amane-scrape','amane-organize') {Start-AvbdExternalSubmission $lease}
        $value=& $Work; $ok=$true; return $value
    }
    finally { Exit-AvbdTaskStep $lease $ok $value }
}

function Invoke-AvbdRecordStep($Record,[string]$Step,[scriptblock]$Work) {
    return Invoke-AvbdTaskStep $Record.key $Step $Work (Get-AvbdTaskGeneration $Record)
}

function Invoke-AvbdRecoveryStep([string]$Key,[string]$Hash,[string]$Step,[scriptblock]$Work) {
    $journal=(Read-State (Join-Path $stateRoot 'download-intake.json')) ?? @{}
    $keys=if ($Key -match '^[a-f0-9]{40,64}-[0-9]+$') { @($Key) }
        else { @($journal.Keys | Where-Object {$_ -like "$Hash-*"} | Sort-Object) }
    $download=Get-AvbdDownloadInstance $Hash -Optional
    if ($download) {
        if ($Key -eq $Hash) {
            $keys=@($keys | Where-Object {
                ($journal[$_].downloadInstanceKey -ceq $download.key -and $journal[$_].downloadInstanceGeneration -ceq $download.taskGeneration) -or
                (!$journal[$_].downloadInstanceKey -and [string]$journal[$_].hostJob -in @([string]$download.hostJob,[string]$download.jobId))
            })
        }
        $keys=@($download.key)+$keys
    }
    $leases=[Collections.Generic.List[object]]::new()
    $ok=$false
    $value=$null
    try {
        foreach ($member in $keys) {
            $gen=if($download -and $member -eq $download.key){$download.taskGeneration}else{Get-AvbdTaskGeneration $journal[$member]}
            $leases.Add((Enter-AvbdTaskStep $member $Step $gen))
        }
        $replays=@($leases | Where-Object replay)
        if ($replays.Count) {
            if ($replays.Count -ne $leases.Count) {Fail '[CANCEL] 关联任务的回执未一致归账，停止重复提交。'}
            if (!$replays[0].result.id -or @($replays | Where-Object {$_.result.id -ne $replays[0].result.id}).Count) {
                Fail '[CANCEL] 关联任务的外部回执冲突，停止重复提交。'
            }
            $value=$replays[0].result
        } else {
            if ($Step -in 'amane-scan','amane-scrape','amane-organize') {
                foreach ($lease in $leases) {Start-AvbdExternalSubmission $lease}
            }
            $value=& $Work
        }
        $ok=$true
        return $value
    } finally {
        foreach ($lease in $leases) { if (!$lease.replay) {Exit-AvbdTaskStep $lease $ok $value} }
    }
}
