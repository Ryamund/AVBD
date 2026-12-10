param([Parameter(Mandatory)][string]$Runtime,[ValidateSet('Thunder','qB')][string]$Provider)
$ErrorActionPreference='Stop'
. (Join-Path $Runtime 'Control.ps1') -Library
$live=$stateRoot
$cfg=Read-State (Join-Path $live 'download-intake-config.json')
$lab='D:\AVBD-DownloaderLab\XunleiBridge\Library'
if (!(Test-Path -LiteralPath $lab -PathType Container)) { throw 'Missing isolated Emby library' }
$run='replay-'+$Provider+'-'+[guid]::NewGuid().ToString('N').Substring(0,10)
$stateRoot=Join-Path 'D:\AVBD-DownloaderLab\IntakeMeasure' $run
$stateLog=Join-Path $stateRoot 'logs'
[void][IO.Directory]::CreateDirectory($stateLog)
$stateFile=Join-Path $stateRoot 'library-refresh.json'
$settings.libraryRoot=$lab
$types=@('.mp4','.mkv','.webm','.avi','.mov','.m4v')
$qb=Open-QbSession (Get-WslGateway)
try {$torrents=@(Get-QbTasks $qb)} finally {Close-QbSession $qb}
$hash=if($Provider -eq 'qB'){($torrents | Where-Object name -eq 'Sintel').hash}else{
    (Get-ThunderVideos | Where-Object { [IO.Path]::GetFileName($_.source) -eq 'Tears of Steel.webm' }).hash
}
if (@($hash).Count -ne 1 -or $hash -notmatch '^[a-f0-9]{40}$'){throw 'Expected unique licensed reference'}
$cfg.ignoreHashes=@(@($torrents.hash)+@((Get-ThunderVideos).hash) | Where-Object {$_ -and $_ -ne $hash} | Sort-Object -Unique)
$cfg.publishRoot=Join-Path $lab $run
$cfg.stageRoot=Join-Path $cfg.stageRoot $run
Save-State (Join-Path $stateRoot 'download-intake-config.json') $cfg
$clock=[Diagnostics.Stopwatch]::StartNew()
$published=Invoke-DownloadIntake $types
$elapsed=$clock.Elapsed.TotalSeconds
$r=(Read-State (Join-Path $stateRoot 'download-intake.json')).Values | Select-Object -First 1
if(!$published -or !$r.refreshId){throw "Replay stopped before scan: $($r.stage) $($r.outcome)"}
$result=Invoke-LibraryRefresh
$probe=@(Confirm-LibraryEntries @(@{id='exact';path=$r.target;subtitles=@()}))
$amane=Get-Amane "tasks/$($r.refreshId)"
$record=[ordered]@{run=$run;runtime=$Runtime;provider=$Provider;intakeSeconds=$elapsed;
    visibleBySeconds=$clock.Elapsed.TotalSeconds;amaneTask=$amane.id;amaneStatus=$amane.status;
    item=if($probe.Count -eq 1){$probe[0].item};path=$r.target;source=$r.source;refresh=$result;startOfClock='re-exposure of genuine completed task (not network completion)'}
Save-State (Join-Path $stateRoot 'measurement.json') $record
$record | ConvertTo-Json -Depth 6
