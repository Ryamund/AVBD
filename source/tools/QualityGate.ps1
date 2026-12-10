#Requires -Version 7.4
param(
    [ValidateSet('List','Run')][string]$Action='Run',
    [ValidateSet('SAFE_UNIT','SAFE_INTEGRATION','FORMAL_ENVIRONMENT','GUI_INTERACTION','DESTRUCTIVE_OR_LEGACY')][string[]]$Category,
    [string[]]$Id,
    [string]$ReportPath
)
$ErrorActionPreference='Stop'
$arguments=@('-B',(Join-Path $PSScriptRoot 'quality_gate.py'),'--action',$Action)
foreach($value in $Category){$arguments+=@('--category',$value)}
foreach($value in $Id){$arguments+=@('--id',$value)}
if($ReportPath){$arguments+=@('--report',$ReportPath)}
& python @arguments
exit $LASTEXITCODE
