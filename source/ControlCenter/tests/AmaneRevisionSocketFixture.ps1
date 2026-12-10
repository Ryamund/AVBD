#Requires -Version 7.4
param([Parameter(Mandatory)][string]$Lab,[Parameter(Mandatory)][int]$Port,[Parameter(Mandatory)][string]$Runtime,
      [switch]$ApiBase,[switch]$RejectHandshake,[switch]$CheckFormats,
      [int]$ExpectedServerPid)
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$origin="http://127.0.0.1:$Port"
$settings=@{amaneUrl=$origin;amaneData=(Join-Path $Lab 'data')}
$settings.amaneExe='D:\Applications\Amane\onedir\Amane.Server.exe'
if ($ApiBase) { $settings.amaneUrl=$origin+'/api/' }
function Fail($Message) { throw $Message }
function Request-Local($Base,$Path,$Headers=@{}) {
    Invoke-WebRequest -Uri ($Base+$Path) -Headers $Headers -NoProxy -TimeoutSec 3 -SkipHttpErrorCheck -MaximumRedirection 0
}
function Get-Amane($Path) {
    $marker=Join-Path $settings.amaneData 'token'
    $headers=if ([IO.File]::Exists($marker)) { @{Authorization=('Bearer '+[IO.File]::ReadAllText($marker).Trim())} } else { @{} }
    Invoke-RestMethod -Uri "$origin/api/$Path" -Headers $headers -NoProxy -TimeoutSec 3 -MaximumRedirection 0
}
function Assert-AmaneInstance {
    $details=Get-Amane 'system/desktop'
    if ($details.data_dir -ne $settings.amaneData) { throw 'isolated instance identity mismatch' }
    return $details
}
function Write-Log($Component,$Message) { [Console]::Error.WriteLine("$Component $Message") }
. (Join-Path $Runtime 'AmaneEvents.ps1')
if ($CheckFormats) {
    . (Join-Path $Runtime 'IntakeNative.ps1')
    # Scope the observer check to this fixture's explicit process. A formal
    # Amane instance may coexist and must never be stopped or reconfigured.
    function Get-IntakeAmaneBootTime {
        if ($ExpectedServerPid -le 0 -or $Port -eq 18000) { throw 'missing isolated server identity' }
        $process = Get-Process -Id $ExpectedServerPid -ErrorAction Stop
        if ($process.Path -ne $settings.amaneExe) { throw 'isolated server executable mismatch' }
        $listeners = @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction Stop)
        if (!$listeners.Count -or @($listeners | Where-Object OwningProcess -ne $ExpectedServerPid).Count) {
            throw 'isolated listener owner mismatch'
        }
        [void](Assert-AmaneInstance)
        $process.StartTime.ToUniversalTime()
    }
    try {
        Assert-IntakeWatcherExtensions
        Write-Output 'watcher extension guard accepted'
    } catch {
        Write-Output ('watcher extension guard rejected '+$_.Exception.Message)
        exit 7
    }
    exit 0
}
$secure=Get-AmaneEventUri ([Uri]'https://localhost:18443/api/')
if ($secure.Scheme -ne 'wss' -or $secure.AbsolutePath -ne '/api/ws' -or $secure.Port -ne 18443) {
    throw 'HTTPS did not map to same-port WSS'
}
if ($RejectHandshake) {
    function Get-AmaneEventUri([Uri]$ApiBase) {
        $wrong=[UriBuilder]::new([Uri]::new($ApiBase,'/ws'))
        $wrong.Scheme='ws'
        return $wrong.Uri
    }
}
$observed=Join-Path $Lab 'observed.jsonl'
$socket=New-AmaneEventSocket
$timeout=[DateTimeOffset]::UtcNow.AddSeconds(40)
if ($RejectHandshake) { $timeout=[DateTimeOffset]::UtcNow.AddSeconds(4) }
try {
    while ([DateTimeOffset]::UtcNow -lt $timeout -and ![IO.File]::Exists((Join-Path $Lab 'stop.client'))) {
        foreach ($event in @(Read-AmaneEventSocket $socket)) {
            $record=$event
            if ($event.type -eq 'connection.ready') {
                $media=Get-Amane 'media?limit=20'
                $record=@{type=$event.type;mediaIds=@($media.items | ForEach-Object id)}
            }
            $line=ConvertTo-Json -InputObject $record -Depth 6 -Compress
            [IO.File]::AppendAllText($observed,$line+[Environment]::NewLine)
        }
        Start-Sleep -Milliseconds 100
    }
} finally { Close-AmaneEventSocket $socket }
