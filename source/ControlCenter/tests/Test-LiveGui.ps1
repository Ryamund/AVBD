#Requires -Version 7.4
param([Parameter(Mandatory)][string]$Release,[Parameter(Mandatory)][string]$TestDirectory)
$ErrorActionPreference = 'Stop'
$source = Split-Path -Parent $PSScriptRoot
$build = Join-Path $TestDirectory 'build'
$feed = Join-Path $TestDirectory 'offline-feed'
foreach ($dir in @($build,$feed)) { [void][IO.Directory]::CreateDirectory($dir) }
foreach ($file in @('AVBD.ControlCenter.csproj','ControlClient.cs','ControlWindow.cs')) {
    Copy-Item -LiteralPath (Join-Path $source $file) -Destination $TestDirectory
}
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'LiveGuiProgram.cs') -Destination $TestDirectory
$env:DOTNET_CLI_HOME = Join-Path (Split-Path -Parent (Split-Path -Parent $Release)) 'build-cache'
$env:DOTNET_CLI_TELEMETRY_OPTOUT = '1'
$env:DOTNET_GENERATE_ASPNET_CERTIFICATE = 'false'
$proj = Join-Path $TestDirectory 'AVBD.ControlCenter.csproj'
& dotnet restore $proj --source $feed '-p:NuGetAudit=false'
if ($LASTEXITCODE) { throw 'Live GUI harness restore failed.' }
& dotnet build $proj -c Release --no-restore --disable-build-servers '-p:AssemblyName=AVBD.LiveCheck' '-p:UseSharedCompilation=false' -o $build
if ($LASTEXITCODE) { throw 'Live GUI harness build failed.' }
$report = Join-Path $TestDirectory 'gui-live.json'
$shell = (Get-Process -Id $PID).Path
$control = Join-Path $Release 'runtime\Control.ps1'
$exe = Join-Path $build 'AVBD.LiveCheck.exe'
$argsList = @($control,$shell,$report) | ForEach-Object { '"' + $_ + '"' }
$p = Start-Process -FilePath $exe -ArgumentList $argsList -PassThru
if (!$p.WaitForExit(260000)) { throw 'Live GUI harness deadline reached; state preserved for diagnosis.' }
Get-Content -LiteralPath $report -Raw
if ($p.ExitCode) { throw "Live GUI harness failed, see $report." }
