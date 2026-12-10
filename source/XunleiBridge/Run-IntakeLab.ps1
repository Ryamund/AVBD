[CmdletBinding()]
param([ValidateRange(1,300)][int]$Seconds=120)
$ErrorActionPreference='Stop'
$root='D:\AVBD-DownloaderLab\XunleiBridge'
$python=(Get-Command python.exe -ErrorAction Stop).Source
$stopAt=[DateTimeOffset]::UtcNow.AddSeconds($Seconds)
do {
    & $python -B (Join-Path $PSScriptRoot intake.py) --seconds 0
    if ($LASTEXITCODE) { throw 'Independent completion consumer failed.' }
    & (Join-Path $PSScriptRoot 'Refresh-EmbyLab.ps1') | Out-Null
    Start-Sleep -Seconds 3
} while ([DateTimeOffset]::UtcNow -lt $stopAt)
'Intake and test-library refresh window finished.'
