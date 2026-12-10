#Requires -Version 7.4
param(
    [Parameter(Mandatory)][string]$Release,
    [Parameter(Mandatory)][string]$Evidence,
    [int]$Count=1, [switch]$AlreadyRunning, [switch]$PreStopBridge,
    [ValidateSet('any','online','offline')][string]$Connection='any',
    [switch]$Viewing
)
$ErrorActionPreference='Stop'
$control=Join-Path $Release 'runtime\Control.ps1'
function Control([string]$Name) {
    $value=& $control -Action $Name | ConvertFrom-Json
    if (!$value.success) {throw "$Name $($value.message)"}
    return $value.data
}
for ($round=1;$round -le $Count;$round++) {
    if (!$AlreadyRunning -or $round -gt 1) {Control 'start-workbench'}
    $before=Control 'get-status'
    if (!$before.modes.A.healthy -or !$before.services.Thunder.running) {throw 'A startup incomplete'}
    $online=$before.services.Thunder.ready
    if (($Connection -eq 'online' -and !$online) -or ($Connection -eq 'offline' -and $online)) {throw "unexpected connection $online"}
    if ($Viewing -and !$before.modes.B.healthy) {throw 'Emby not ready before shutdown'}
    $embyIds=@($before.services.Emby.pids)
    $bridgeId=[int](Get-Content 'D:\MediaLibrary\Downloads\WindowsThunder\Data\bridge.pid')
    $children=@(Get-CimInstance Win32_Process -Filter "ParentProcessId=$bridgeId AND Name='ffmpeg.exe'")
    $identity=& (Join-Path $PSScriptRoot '..\InstallShortcut.ps1') -Program (Join-Path $Release 'AVBD.ControlCenter.exe') -VerifyOnly -RequireRunning
    if ($PreStopBridge) {& (Join-Path $Release 'runtime\thunder\Lab.ps1') -Action Stop -Production | Out-Null}
    $time=[Diagnostics.Stopwatch]::StartNew()
    Control 'stop-workbench'
    $elapsed=$time.Elapsed.TotalSeconds
    $after=Control 'get-status'
    if (!$after.modes.A.actualOff -or $after.services.Thunder.running -or (Get-Process -Id $bridgeId -ErrorAction SilentlyContinue)) {throw 'A or bridge still running'}
    foreach ($child in $children) {
        $remaining=Get-CimInstance Win32_Process -Filter "ProcessId=$($child.ProcessId)"
        if ($remaining -and $remaining.CreationDate -eq $child.CreationDate){throw 'Verification process still running'}
    }
    if ($Viewing -and (!$after.modes.B.healthy -or ($embyIds -join ',') -ne ($after.services.Emby.pids -join ','))) {throw 'Emby interrupted'}
    $row=[ordered]@{at=(Get-Date -Format o);version=$identity.version;window=$identity.windowPid;worker=$identity.workerPid;
        online=$online;alreadyExited=[bool]$PreStopBridge;active=$before.services.Thunder.active;pendingRefresh=$before.refresh.count;
        decoderCount=$children.Count;off=$after.modes.A.actualOff;seconds=[math]::Round($elapsed,1);
        embyBefore=$embyIds;embyAfter=$after.services.Emby.pids;services=$after.services}
    $line=$row | ConvertTo-Json -Compress -Depth 5
    Add-Content -LiteralPath $Evidence -Value $line
    $line
}
