#Requires -Version 7.4
. (Join-Path $PSScriptRoot 'Control.ps1') -Library
$script:operation = 'library-monitor'
$lock = Enter-ProjectLock 'library-monitor' 1
$watcher = $null
$owned = Join-Path $stateRoot 'library-worker.json'
$stop = Join-Path $stateRoot 'library-worker-stop.json'
$instance = [Guid]::NewGuid().ToString('N')
$videoTypes = @(Get-AvbdIntakeExtensions)
$trackTypes = @('.srt','.ass','.ssa','.vtt','.sub')
$pending = @{}
$names = @('Created','Renamed','Changed','Error')
$completionWatchers = @()
$refreshJob = $null
$reconcileJob = $null
$refreshRequested = $false
. (Join-Path $PSScriptRoot 'AmaneEvents.ps1')
$amaneSocket=New-AmaneEventSocket
$amaneEvents=@()
$intakeRetryAfter=[DateTimeOffset]::MinValue
try {
    $watcher = [IO.FileSystemWatcher]::new($settings.libraryRoot)
    $watcher.IncludeSubdirectories = $true
    $watcher.NotifyFilter = [IO.NotifyFilters]'FileName, LastWrite, Size'
    foreach ($name in $names) {
        [void](Register-ObjectEvent -InputObject $watcher -EventName $name -SourceIdentifier "avbd.$name")
    }
    $watcher.EnableRaisingEvents = $true
    foreach ($dir in @($settings.completedRoot,(Join-Path $settings.thunderRoot 'Completed'))) {
        if (![IO.Directory]::Exists($dir)) { continue }
        $signal=[IO.FileSystemWatcher]::new($dir)
        $signal.IncludeSubdirectories=$true
        $signal.NotifyFilter=[IO.NotifyFilters]'FileName, DirectoryName'
        $completionWatchers+= $signal
        foreach ($eventName in 'Created','Renamed','Error') {
            [void](Register-ObjectEvent $signal $eventName -SourceIdentifier "avbd.complete.$($completionWatchers.Count).$eventName")
        }
        $signal.EnableRaisingEvents=$true
    }
    $profileDir=Join-Path ${env:ProgramFiles(x86)} 'Thunder Network\Thunder\Profiles'
    if ([IO.Directory]::Exists($profileDir)) {
        $dbWatcher=[IO.FileSystemWatcher]::new($profileDir,'TaskDb.dat*')
        $dbWatcher.NotifyFilter=[IO.NotifyFilters]'FileName, LastWrite, Size'
        $completionWatchers+=$dbWatcher
        foreach ($eventName in 'Created','Renamed','Changed','Error') {
            [void](Register-ObjectEvent $dbWatcher $eventName -SourceIdentifier "avbd.thunder-db.$eventName")
        }
        $dbWatcher.EnableRaisingEvents=$true
    }
    $wakes = @(
        @{dir=(Join-Path $settings.thunderRoot 'Data');filter='intake-completion.wake';name='bridge'},
        @{dir=$stateRoot;filter='intake-*-wake.json';name='local'}
    )
    foreach ($wake in $wakes) {
        if (![IO.Directory]::Exists($wake.dir)) { continue }
        $signal = [IO.FileSystemWatcher]::new($wake.dir,$wake.filter)
        $signal.NotifyFilter = [IO.NotifyFilters]'FileName, LastWrite'
        $completionWatchers += $signal
        foreach ($eventName in 'Created','Renamed','Changed','Error') {
            [void](Register-ObjectEvent $signal $eventName -SourceIdentifier "avbd.wake.$($wake.name).$eventName")
        }
        $signal.EnableRaisingEvents = $true
    }
    Save-State $owned @{ pid=$PID; started=(Get-Process -Id $PID).StartTime.ToUniversalTime().Ticks; instance=$instance
        runtime=$PSScriptRoot; settingsHash=$loadedSettingsHash }
    $finishing = $false
    $nextIntake = [DateTimeOffset]::UtcNow
    $nextRefresh = [DateTimeOffset]::UtcNow
    $nextReconcile=[DateTimeOffset]::UtcNow.AddMinutes(5)
    $manualThunder=(Join-Path $settings.completedRoot 'Manual\Thunder').TrimEnd('\')+'\'
    $nextEventCheck=[DateTimeOffset]::UtcNow
    $discoverIntake=$true
    $nextLocal=$nextEventCheck
    $localWork=$null
    do {
        $flags = Read-State $stop
        if ($flags.instance -eq $instance) {
            $watcher.EnableRaisingEvents = $false
            $finishing = $true
        }
        foreach ($event in @(Get-Event | Where-Object SourceIdentifier -Like 'avbd.*')) {
            Remove-Event -EventIdentifier $event.EventIdentifier
            if ($event.SourceIdentifier -like 'avbd.wake.*') {
                if ($event.SourceIdentifier -like '*.Error') { $nextReconcile=[DateTimeOffset]::UtcNow }
                $nextIntake=[DateTimeOffset]::UtcNow
                if ($event.SourceIdentifier -like 'avbd.wake.bridge.*') { $discoverIntake=$true }
                elseif ($event.SourceEventArgs.Name -eq 'intake-local-wake.json') { $nextLocal=$nextIntake }
                elseif ((Get-RefreshState).library_refresh_pending) { $refreshRequested=$true }
                continue
            }
            if ($event.SourceIdentifier -like 'avbd.thunder-db.*') {
                if ($event.SourceIdentifier -like '*.Error') {$nextReconcile=[DateTimeOffset]::UtcNow; $nextEventCheck=$nextReconcile}
                elseif ($event.SourceEventArgs.Name -in 'TaskDb.dat','TaskDb.dat-wal','TaskDb.dat-journal' -and !$nextEventCheck) {
                    $nextEventCheck=[DateTimeOffset]::UtcNow.AddMilliseconds(500)
                }
                continue
            }
            if ($event.SourceIdentifier -like 'avbd.complete.*') {
                $now=[DateTimeOffset]::UtcNow
                $changed=[string]$event.SourceEventArgs.FullPath
                if ($event.SourceIdentifier -like '*.Error') {$nextReconcile=$now; $nextEventCheck=$now}
                elseif ($changed.StartsWith($manualThunder,[StringComparison]::OrdinalIgnoreCase) -and !$nextEventCheck) {
                    $nextEventCheck=$now.AddMilliseconds(500)
                } elseif ($changed.StartsWith((Join-Path $settings.completedRoot 'Manual\Local').TrimEnd('\')+'\',[StringComparison]::OrdinalIgnoreCase)) {
                    $nextLocal=$now
                } elseif ([IO.Path]::GetExtension($changed) -in $videoTypes) {
                    $discoverIntake=$true
                    $nextIntake=$now
                }
                continue
            }
            if ($event.SourceIdentifier -eq 'avbd.Error') {
                $nextReconcile=[DateTimeOffset]::UtcNow
                Write-Log 'Library' '文件监控报告队列溢出或异常，已安排正式库对账。'
                continue
            }
            $path = $event.SourceEventArgs.FullPath
            $extension = [IO.Path]::GetExtension($path)
            if ($extension -in $videoTypes -or ($event.SourceIdentifier -ne 'avbd.Changed' -and
                ($extension -eq '.nfo' -or $extension -in $trackTypes))) {
                $folder = [IO.Path]::GetDirectoryName($path)
                if ($pending.Count -lt 256 -or $pending.ContainsKey($folder)) {
                    $pending[$folder] = [DateTimeOffset]::UtcNow.AddSeconds(4)
                }
            }
        }
        $queued = $false
        if($localWork -and $localWork.HasExited){
            if($localWork.ExitCode -eq 10){$nextEventCheck=[DateTimeOffset]::UtcNow; $nextLocal=$nextEventCheck}
            elseif($localWork.ExitCode){Write-Log 'Intake' '本地导入检查未完成，将重新核验。'}
            $localWork.Dispose();$localWork=$null
        }
        if(!$finishing -and !$localWork -and [DateTimeOffset]::UtcNow -ge $nextLocal){
            $launch=[Diagnostics.ProcessStartInfo]::new((Get-Command python.exe).Source)
            $launch.UseShellExecute=$false;$launch.CreateNoWindow=$true
            foreach($arg in @('-B',(Join-Path $PSScriptRoot 'local_media.py'),'work')){$launch.ArgumentList.Add($arg)}
            $localWork=[Diagnostics.Process]::Start($launch)
            $nextLocal=[DateTimeOffset]::UtcNow.AddSeconds(15)
        }
        if (!$finishing -and $nextEventCheck -and [DateTimeOffset]::UtcNow -ge $nextEventCheck) {
            $nextEventCheck=$null
            try {
                if (Invoke-IntakeReconciliation -EventOnly) {
                    $discoverIntake=$true
                    $nextIntake=[DateTimeOffset]::UtcNow
                }
            } catch { Write-Log 'Intake' "完成通知核实待重试。$(Get-SafeError $_)" }
        }
        if ($reconcileJob -and $reconcileJob.State -notin 'Running','NotStarted') {
            if ($reconcileJob.State -eq 'Failed') { Write-Log 'Intake' '补偿对账失败，保留持久入库记录。' }
            Remove-Job $reconcileJob
            $reconcileJob=$null
            $discoverIntake=$true
            $nextIntake=[DateTimeOffset]::UtcNow
            $refreshRequested=$true
        }
        if (!$finishing -and !$reconcileJob -and [DateTimeOffset]::UtcNow -ge $nextReconcile -and (Get-ModeEvent 'A').state -ne 'STOPPING') {
            $reconcileJob=Start-ThreadJob -ArgumentList (Join-Path $PSScriptRoot 'Control.ps1') -ScriptBlock {
                param($control)
                . $control -Library
                Invoke-IntakeReconciliation
            }
            $nextReconcile=[DateTimeOffset]::UtcNow.AddMinutes(5)
            $nextEventCheck=[DateTimeOffset]::UtcNow
        }
        $now=[DateTimeOffset]::UtcNow
        if (!$finishing -and !$amaneEvents.Count) {
            $amaneEvents+=@(Read-AmaneEventSocket $amaneSocket)
        }
        if (!$finishing -and $now -ge $intakeRetryAfter -and
            ($amaneEvents.Count -or ($nextIntake -and $now -ge $nextIntake)) -and (Get-ModeEvent 'A').state -ne 'STOPPING') {
            try {
                $result=Invoke-DownloadIntake $videoTypes -Discover:$discoverIntake -AmaneEvents $amaneEvents
                $amaneEvents=@()
                $discoverIntake=$false
                $queued=$result.queued
                $nextIntake=if ($result.nextUtc) { [DateTimeOffset]$result.nextUtc }
            } catch {
                Write-Log 'Intake' "持久入库队列暂不可推进。$(Get-SafeError $_)"
                $intakeRetryAfter=[DateTimeOffset]::UtcNow.AddSeconds(2)
                $nextIntake=$intakeRetryAfter
            }
        }
        $managed=$null
        foreach ($folder in @($pending.Keys)) {
            if ($pending[$folder] -gt [DateTimeOffset]::UtcNow) { continue }
            $pending.Remove($folder)
            if (![IO.Directory]::Exists($folder)) { continue }
            $files = @(Get-ChildItem -LiteralPath $folder -File -ErrorAction SilentlyContinue)
            foreach ($video in $files | Where-Object Extension -In $videoTypes) {
                $nfo = [IO.Path]::ChangeExtension($video.FullName,'.nfo')
                if (![IO.File]::Exists($nfo)) { continue }
                try {
                    [void](Assert-PublishedFile $nfo)
                    $checked = Assert-PublishedFile $video.FullName
                    if ($null -eq $managed) {
                        $managed=@{}
                        $journal=Read-State (Join-Path $stateRoot 'download-intake.json')
                        foreach ($item in $journal.Values) {
                            if ($item.ownerVersion -eq 2 -and $item.target -and $item.stage -ne 'done') { $managed[$item.target]=$true }
                        }
                    }
                    if ($managed.ContainsKey($checked)) { continue }
                    $opened = [IO.File]::Open($checked,'Open','Read','Read')
                    $opened.Dispose()
                    $stem = $video.BaseName + '.'
                    $tracks = @($files | Where-Object {
                        $_.Name.StartsWith($stem,[StringComparison]::OrdinalIgnoreCase) -and $_.Extension -in $trackTypes
                    } | ForEach-Object FullName)
                    [void](Add-LibraryRefresh $checked $tracks '' $true)
                    $queued = $true
                } catch [IO.IOException] {
                    if (!$finishing) { $pending[$folder] = [DateTimeOffset]::UtcNow.AddSeconds(8) }
                } catch { Write-Log 'Library' "发布通知暂未完成。$(Get-SafeError $_)" }
            }
        }
        $retry = !$finishing -and [DateTimeOffset]::UtcNow -ge $nextRefresh
        if ($retry) { $nextRefresh = [DateTimeOffset]::UtcNow.AddMinutes(2) }
        if ($refreshJob -and $refreshJob.State -notin 'Running','NotStarted') {
            if($refreshJob.State -eq 'Failed'){Write-Log 'Library' '刷新任务失败，保留待刷新记录。'}
            Remove-Job $refreshJob
            $refreshJob=$null
            $nextIntake=[DateTimeOffset]::UtcNow
        }
        if ($queued -or ($retry -and (Get-RefreshState).library_refresh_pending)) { $refreshRequested=$true }
        if (!$finishing -and !$refreshJob -and $refreshRequested) {
            $refreshRequested=$false
            if ((Get-EmbyIdentity) -eq $settings.embyServerId) {
            $refreshJob=Start-ThreadJob -ArgumentList (Join-Path $PSScriptRoot 'Control.ps1'),$stop,$instance -ScriptBlock {
                param($control,$stopFile,$owner)
                . $control -Library
                [void](Invoke-LibraryRefresh { (Read-State $stopFile).instance -eq $owner })
            }
            }
        }
        if (!$finishing -or $pending.Count) {
            if ($finishing -or !$nextIntake -or [DateTimeOffset]::UtcNow -lt $nextIntake) { [void](Wait-Event -Timeout 1) }
        }
    } while (!$finishing -or $pending.Count)
} catch { Write-Log 'Library' "入库监控退出。$(Get-SafeError $_)" }
finally {
    Close-AmaneEventSocket $amaneSocket
    $amaneSocket.message.Dispose()
    if($localWork){if(!$localWork.HasExited){$localWork.Kill($true)};$localWork.Dispose()}
    if ($refreshJob) { [void](Wait-Job $refreshJob -Timeout 20) }
    if ($reconcileJob) { [void](Wait-Job $reconcileJob -Timeout 20) }
    Get-EventSubscriber | Where-Object { $_.SourceIdentifier -like 'avbd.complete.*' -or
        $_.SourceIdentifier -like 'avbd.thunder-db.*' -or $_.SourceIdentifier -like 'avbd.wake.*' } |
        Unregister-Event -ErrorAction SilentlyContinue
    foreach($signal in $completionWatchers){$signal.Dispose()}
    if ($watcher) { $watcher.Dispose() }
    foreach ($name in $names) { Unregister-Event -SourceIdentifier "avbd.$name" -ErrorAction SilentlyContinue }
    # Leave the last PID metadata for diagnosis. A new start replaces it atomically.
    $lock.Dispose()
}
