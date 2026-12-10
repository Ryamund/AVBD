#Requires -Version 7.4
param([Parameter(Mandatory)][string]$LiteralPath,
      [ValidatePattern('^[a-fA-F0-9]{64}$')][string]$Sha256, [string]$FilmNumber)
$ErrorActionPreference='Stop'
$shortcut=Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) 'AVBD 影视控制中心.lnk'
$program=(New-Object -ComObject WScript.Shell).CreateShortcut($shortcut).TargetPath
$root=[IO.Path]::GetFullPath('D:\Applications\AVBD-ControlCenter\releases')+'\'
if(!$program -or ![IO.Path]::GetFullPath($program).StartsWith($root,[StringComparison]::OrdinalIgnoreCase)){throw '无法确认正式 AVBD 版本。'}
$control=Join-Path (Split-Path -Parent $program) 'runtime\Control.ps1'
$reply=& $control -Action import-local -MediaPath (Get-Item -LiteralPath $LiteralPath).FullName -FilmNumber $FilmNumber -ExpectedHash $Sha256 | ConvertFrom-Json
if(!$reply.success){throw $reply.message}
$reply.message
