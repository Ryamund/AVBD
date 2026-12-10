#Requires -Version 7.4
param(
    [string]$Destination = 'D:\Applications\AVBD-ControlCenter',
    [string]$StableProgram,
    [string]$ThunderDependencies = 'D:\MediaLibrary\Downloads\WindowsThunder\dependencies'
)
$ErrorActionPreference = 'Stop'
$gate = Join-Path (Split-Path -Parent $PSScriptRoot) 'tools/QualityGate.ps1'
if (!(Test-Path -LiteralPath $gate)) { throw 'QualityGate missing; build blocked.' }
$gateOutput = & (Get-Process -Id $PID).Path -NoProfile -NonInteractive -File $gate -Action Run
if ($LASTEXITCODE -ne 0) { throw "QualityGate failed; build blocked: $gateOutput" }
$gateResult = $gateOutput | ConvertFrom-Json
if (!$gateResult.report -or !(Test-Path -LiteralPath $gateResult.report)) { throw 'QualityGate report missing; build blocked.' }
$gateHash = (Get-FileHash -LiteralPath $gateResult.report).Hash
Write-Host "QualityGate passed: $($gateResult.report) SHA256 $gateHash"
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
$buildId = [Guid]::NewGuid().ToString('N')
$Destination = [IO.Path]::GetFullPath($Destination)
$store = Join-Path $Destination 'releases'
if (!$StableProgram) {
    if ($Destination -ne 'D:\Applications\AVBD-ControlCenter') {
        throw 'Specify -StableProgram when using a separate release store.'
    }
    # Read only the current shortcut file to identify the actual rollback baseline.
    $shortcut = Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) 'AVBD 影视控制中心.lnk'
    if (!(Test-Path -LiteralPath $shortcut -PathType Leaf)) {throw 'Stable shortcut missing. Specify -StableProgram.'}
    $shell = New-Object -ComObject WScript.Shell
    $StableProgram = $shell.CreateShortcut($shortcut).TargetPath
}
if (!$StableProgram) {throw 'The previous stable release must be identified.'}
$hostExe = (Get-Process -Id $PID).Path
$trace = Join-Path (Split-Path -Parent $PSScriptRoot) 'tools/ReleaseTrace.ps1'
$staging = Join-Path $Destination "staging/$buildId/package"
$release = Join-Path $store $buildId
Write-Host "Build $buildId $stamp. Evidence directory $staging"
$stageArgs = @(
    '-Mode', 'StageBuild', '-Destination', $Destination, '-BuildId', $buildId,
    '-StableProgram', $StableProgram, '-Dependencies', $ThunderDependencies,
    '-GateReport', $gateResult.report, '-GateHash', $gateHash
)
$stageOutput = & $hostExe -NoProfile -NonInteractive -File $trace @stageArgs
if ($LASTEXITCODE -ne 0) {throw "Staging failed. Build $buildId. $stageOutput"}
$stage = $stageOutput | ConvertFrom-Json
if ($stage.result -ne 'PASS' -or $stage.buildId -ne $buildId -or
    [IO.Path]::GetFullPath($stage.staging) -ne [IO.Path]::GetFullPath($staging)) {
    throw "Invalid staging result for build $buildId."
}

$traceOutput = & $hostExe -NoProfile -NonInteractive -File $trace -Mode Verify -ReleaseRoot $staging -ReleaseStore $store
if ($LASTEXITCODE -ne 0) {throw "Release verification failed. Build $buildId. $traceOutput"}
$verified = $traceOutput | ConvertFrom-Json
if ($verified.result -ne 'PASS' -or $verified.buildId -ne $buildId -or
    $verified.sourceDigest -ne $stage.sourceDigest -or $verified.payloadDigest -ne $stage.payloadDigest) {
    throw "Invalid verification result for build $buildId."
}
# Same-volume directory rename. Directory.Move refuses any existing destination.
[IO.Directory]::Move($staging, $release)
[pscustomobject]@{
    buildId=$buildId; version=$verified.version; release=$release
    program=(Join-Path $release 'AVBD.ControlCenter.exe'); source=(Join-Path $release '.avbd/source')
    sourceDigest=$verified.sourceDigest; payloadDigest=$verified.payloadDigest
    previousReleaseId=$verified.previousReleaseId; fileCount=$verified.files
} | ConvertTo-Json
