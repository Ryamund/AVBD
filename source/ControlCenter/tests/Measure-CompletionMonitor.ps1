param([Parameter(Mandatory)][string]$Runtime,[ValidateSet('qB','Thunder')][string]$Provider)
$ErrorActionPreference='Stop'
. (Join-Path $Runtime 'Control.ps1') -Library
$labRoot='D:\AVBD-DownloaderLab\IntakeMeasure'
$tag='monitor-'+$Provider+'-'+[guid]::NewGuid().ToString('N').Substring(0,8)
$root=Join-Path $labRoot $tag
$copy=Join-Path $root 'runtime'
$state=Join-Path $root 'state'
foreach($dir in $copy,(Join-Path $state 'logs')){[void][IO.Directory]::CreateDirectory($dir)}
Get-ChildItem $Runtime -File | Where-Object Extension -in '.ps1','.py' | Copy-Item -Destination $copy
$config=Read-State (Join-Path $stateRoot 'download-intake-config.json')
$used=Get-ChildItem $labRoot -Filter measurement.json -Recurse | ForEach-Object {Read-State $_.FullName} |
    Where-Object {$_.provider -eq $Provider} | Select-Object -First 1
if (!$used -or !(Test-Path -LiteralPath $used.path)){throw 'Expected previously verified laboratory hardlink'}
$config.publishRoot=Split-Path -Parent (Split-Path -Parent $used.path)
$config.stageRoot=Join-Path $config.stageRoot $tag
$realHash=(Split-Path -Leaf (Split-Path -Parent $used.path)).Split('-')[0]
$qb=Open-QbSession (Get-WslGateway)
try {$all=@((Get-QbTasks $qb).hash)+@((Get-ThunderVideos).hash)} finally {Close-QbSession $qb}
if($realHash -notin $all){throw 'No current downloader proof'}
$config.ignoreHashes=$all
$configFile=Join-Path $state 'download-intake-config.json'
Save-State $configFile $config
$settings.state=$state
$settings.libraryRoot=$config.publishRoot
$settings.embyServerId='isolated-monitor-no-refresh'
Save-State (Join-Path $copy 'settings.json') $settings
$worker=Start-Process -FilePath (Get-Process -Id $PID).Path -ArgumentList @('-NoProfile','-NonInteractive','-File',(Join-Path $copy 'Watch-Library.ps1')) -WindowStyle Hidden -PassThru
try {
    $deadline=[DateTime]::UtcNow.AddSeconds(15)
    do {Start-Sleep -Milliseconds 150;$owner=Read-State (Join-Path $state 'library-worker.json')} until ($owner -or $worker.HasExited -or [DateTime]::UtcNow -gt $deadline)
    if(!$owner -or $owner.pid -ne $worker.Id){throw 'Monitor startup not confirmed'}
    Start-Sleep -Milliseconds 1500
    $config.ignoreHashes=@($all | Where-Object {$_ -ne $realHash})
    $t0=[DateTimeOffset]::UtcNow
    Save-State $configFile $config
    $deadline=[DateTime]::UtcNow.AddSeconds(22)
    do {
        Start-Sleep -Milliseconds 125
        $journal=Read-State (Join-Path $state 'download-intake.json')
        $r=$journal.Values | Where-Object refreshId | Select-Object -First 1
    } until ($r -or $worker.HasExited -or [DateTime]::UtcNow -gt $deadline)
    if(!$r -or $r.hash -ne $realHash){throw 'No matching task submitted by running monitor'}
    $task=Get-Amane "tasks/$($r.refreshId)"
    $result=@{provider=$Provider;clock='actual completed proof re-exposed to already running monitor';baseline=$t0.ToString('o');
        seconds=([DateTimeOffset]$r.submittedUtc-$t0).TotalSeconds;task=$r.refreshId;
        status=$task.status;started=$task.started_at;submittedUtc=$r.submittedUtc}
    Save-State (Join-Path $root 'result.json') $result
    $result | ConvertTo-Json
} finally {
    if($owner){Save-State (Join-Path $state 'library-worker-stop.json') @{instance=$owner.instance}}
    if(!$worker.WaitForExit(25000)){throw 'Isolated monitor did not stop in time'}
}
