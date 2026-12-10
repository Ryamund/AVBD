#Requires -Version 7.4
param(
 [Parameter(Mandatory)][ValidateSet('CaptureSource','SealBuild','Verify','StageBuild')][string]$Mode,
 [string]$SourceRoot,
 [string]$ReleaseRoot,[string]$SourceRecord,[string]$Receipt,[string]$RollbackPackage,
 [string]$BuildLog,[Nullable[int]]$BuildExitCode,[string]$BuildStartedAt,[string]$BuildFinishedAt,[string]$ReportPath,
 [string]$Destination,[string]$BuildId,[string]$StableProgram,[string]$GateReport,[string]$GateHash,
 [string]$Dependencies,[string]$ReleaseStore,[switch]$RequirePublished
)
$ErrorActionPreference='Stop'
$arguments=@('-B','-X','utf8',(Join-Path $PSScriptRoot 'release_trace.py'),'--mode',$Mode)
$fields = [ordered]@{
 'source-root'=$SourceRoot; 'release-root'=$ReleaseRoot; 'source-record'=$SourceRecord; receipt=$Receipt
 'rollback-package'=$RollbackPackage; 'build-log'=$BuildLog; 'build-started-at'=$BuildStartedAt
 'build-finished-at'=$BuildFinishedAt; report=$ReportPath; destination=$Destination; 'build-id'=$BuildId
 'stable-program'=$StableProgram; 'gate-report'=$GateReport; 'gate-hash'=$GateHash
 dependencies=$Dependencies; 'release-store'=$ReleaseStore
}
foreach($field in $fields.GetEnumerator()){
 if($field.Value){$arguments+=@(('--' + $field.Key), [string]$field.Value)}
}
if($null -ne $BuildExitCode){$arguments+=@('--build-exit-code',[string]$BuildExitCode)}
if($RequirePublished){$arguments+='--require-published'}
& python @arguments
exit $LASTEXITCODE
