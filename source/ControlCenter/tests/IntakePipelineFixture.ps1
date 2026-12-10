#Requires -Version 7.4
param([Parameter(Mandatory)][string]$Root,[Parameter(Mandatory)][string]$Runtime,[Parameter(Mandatory)][string]$Scenario)
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
trap {
    [Console]::Error.WriteLine($_.ToString() + [Environment]::NewLine + $_.ScriptStackTrace)
    exit 1
}
$script:runtimeRoot=$Runtime
$stateRoot=Join-Path $Root 'state'
$stateFile=Join-Path $stateRoot 'library-refresh.json'
$settings=@{completedRoot=(Join-Path $Root 'complete');libraryRoot=(Join-Path $Root 'library');
    thunderRoot=(Join-Path $Root 'bridge');embyServerId='test-instance';amaneData=(Join-Path $Root 'amane')}
$config=@{enabled=$true;libraryId=2;stageRoot=(Join-Path $Root 'stage');publishRoot=(Join-Path $settings.libraryRoot 'intake')}
foreach ($path in @($stateRoot,$settings.completedRoot,$config.stageRoot,$config.publishRoot,$settings.amaneData,(Join-Path $settings.thunderRoot 'Completed'))) {
    [void][IO.Directory]::CreateDirectory($path)
}
. (Join-Path $Runtime 'Library.ps1')
$realLibraryAdd=(Get-Command Add-LibraryRefresh).ScriptBlock
. (Join-Path $Runtime 'Intake.ps1')
[IO.File]::WriteAllText((Join-Path $settings.amaneData 'config.toml'),'# isolated fixture settings')

function Fail($Message) { throw $Message }
function Get-SafeError($ErrorRecord) { $ErrorRecord.Exception.Message }
function Write-Log($Component,$Message) { [Console]::Error.WriteLine("$Component $Message") }
function Enter-ProjectLock($Name,$Seconds) { [IO.File]::Open((Join-Path $stateRoot "$Name.lock"),'OpenOrCreate','ReadWrite','None') }
function Read-State($Path) {
    if ([IO.File]::Exists($Path)) { ConvertFrom-Json -AsHashtable -Depth 25 ([IO.File]::ReadAllText($Path)) }
}
function Save-State($Path,$Value) { [IO.File]::WriteAllText($Path,(ConvertTo-Json -InputObject $Value -Depth 25 -Compress)) }
function Invoke-IntakeLink($Source,$Target,$Mode,$FileId='') {
    $identity=$script:identities[$Source]
    Assert ($identity -and $identity -eq $FileId) 'source identity changed'
    if ([IO.File]::Exists($Target)) {
        if ($script:identities[$Target] -eq $identity) { return 'same' }
        return 'conflict'
    }
    if ($Mode -eq 'check') { return 'missing' }
    [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($Target))
    [IO.File]::Copy($Source,$Target)
    $script:identities[$Target]=$identity
    return 'linked'
}
function Invoke-IntakeIdentityLink($Source,$Target,$Record,$Role,[switch]$ExistingOnly) {
    # Keep authorized-link calls at the existing synthetic filesystem boundary.
    Assert ($Role -in 'staged','published') 'unexpected link role'
    $mode=if ($ExistingOnly) { 'check' } else { 'link' }
    $result=Invoke-IntakeLink $Source $Target $mode $Record.fileId
    Assert ($result -in 'same','linked') 'fixture target conflict or missing existing link'
    return $result
}
function Assert($Condition,$Message) { if (!$Condition) { throw $Message } }
function Get-IntakeClock { $script:now }
function Get-IntakeAmaneBootTime { [datetime]::UtcNow.AddMinutes(1) }
function Get-MainVideoDecision($Item) { @{decision='main';reason='fixture classification'} }
function Assert-AmaneInstance {
    if ($script:amaneDown) { throw 'Amane unavailable' }
    @{data_dir=$settings.amaneData}
}
function Get-Amane($Path,$Method='GET',$Body) {
    if ($script:amaneDown) { throw 'Amane unavailable' }
    if ($Path -eq 'config') {
        return @{watcher=@{use_polling=$false;media_extensions=$script:extensions}}
    }
    if ($Path -eq 'libraries') {
        return @{items=@(@{id=2;path=$config.stageRoot;automation=$script:automation;ingest='native';recursive=$true;
            auto_organize=$true;move_mode='hardlink';video_template=$config.publishRoot.Replace('\','/')+'/{raw_relpath}';
            write_nfo=$true;copy_resources=@('poster')})}
    }
    if ($Method -eq 'POST') {
        Assert ($Path -eq 'tasks' -and $Body.type -in 'refresh','scrape') 'unexpected Amane write'
        $row=(Read-State $journal).Values | Where-Object {
            ($Body.type -eq 'refresh' -and $_.folder -eq $Body.path) -or
            ($Body.type -eq 'scrape' -and $_.mediaId -eq $Body.media_id)
        } | Select-Object -First 1
        Assert ($row -and ($row.compensationScanAt -or $row.compensationScrapeAt)) 'normal stage posted to Amane'
        $script:calls.Add(@{type=$Body.type;key=$row.key;utc=$script:now.ToString('o')})
        if ($Body.type -eq 'refresh') {
            Assert ($Body.scrape.Count -eq 0 -and !$Body.recursive -and $Body.library_id -eq 2) 'compensation scan scope was unsafe'
            $begin=$script:now.AddMilliseconds(-50).ToString('o')
            $task=New-FixtureTask 'refresh' $Body
            $slot=Register-FixtureNative $row -RegistrationOnly
            $task.status='done'; $task.started_at=$begin; $task.finished_at=$script:now.AddMilliseconds(50).ToString('o')
            $task.result=@{added=1;scrape=0}
        } else {
            $task=Start-FixtureScrape $script:native[$row.key]
        }
        if ($script:lose -eq $Body.type) { $script:lose=''; throw 'response lost after commit' }
        return $task
    }
    if ($Path.StartsWith('media?')) {
        $rows=@($script:native.Values | ForEach-Object media | Where-Object { $_ -and $Path.Contains([IO.Path]::GetFileName([IO.Path]::GetDirectoryName($_.path))) })
        if ($script:native.Count) { [Console]::Error.WriteLine("bounded media query matched $($rows.Count)") }
        return @{items=$rows;total=$rows.Count}
    }
    if ($Path -match '^media/(\d+)$') {
        $id=[long]$Matches[1]
        return ($script:native.Values | ForEach-Object media | Where-Object id -eq $id | Select-Object -First 1)
    }
    if ($Path -match '^tasks/(\d+)/children\?limit=8$') {
        $id=[long]$Matches[1]
        $rows=@($script:tasks.Values | Where-Object { $_.root_task_id -eq $id -and $_.id -ne $id })
        return @{items=$rows;total=$rows.Count}
    }
    if ($Path -match '^tasks/(\d+)$') {
        $id=$Matches[1]
        if ($script:detailLag -eq $id) { $script:detailLag=''; throw 'transient detail failure' }
        if (!$script:tasks[$id]) { throw 'unknown task' }
        return $script:tasks[$id]
    }
    if ($Path -match '^tasks\?type=scrape&type=organize&limit=12&offset=(\d+)&sort_by=created_at&order=desc$') {
        $offset=[int]$Matches[1]
        $roots=@($script:tasks.Values | Where-Object { $_.type -in 'organize','scrape' -and $_.root_task_id -eq $_.id } |
            Sort-Object -Property created_at,id -Descending)
        $items=@($roots | Select-Object -Skip $offset -First 12 | ForEach-Object {
            @{id=$_.id;type=$_.type;created_at=$_.created_at;status=$_.status}
        })
        return @{items=$items;total=$roots.Count}
    }
    throw 'Unexpected isolated Amane route'
}
function New-FixtureTask($Type,$Payload,[long]$Parent=0) {
    $script:high++
    $task=@{id=$script:high;type=$Type;status='queued';payload=$Payload;
        root_task_id=if ($Parent) { $Parent } else { $script:high };created_at=$script:now.ToString('o')}
    $script:tasks[[string]$task.id]=$task
    return $task
}
function Register-FixtureNative($Row,[switch]$RegistrationOnly) {
    Assert ([IO.File]::Exists($Row.stagePath)) 'watcher found no staged link'
    # v0.28.0 can register a file before it has probed its size.
    $slot=@{media=@{id=1000+(++$script:mediaCounter);path=$Row.stagePath;size=$null;library_id=2;
        created_at=$script:now.ToString('o')};scrape=$null;organize=$null}
    $script:native[$Row.key]=$slot
    if (!$RegistrationOnly) { [void](Start-FixtureScrape $slot) }
    $slot
}
function Start-FixtureScrape($Slot) {
    $Slot.scrape=New-FixtureTask 'scrape' @{media_file_id=$Slot.media.id}
    $Slot.scrape
}
function Native-Event($Type,$Data) {
    @{type=$Type;data=$Data;timestamp=$script:now.ToString('o')}
}
function Notify-FixtureStart($Slot,[bool]$Duplicate=$false) {
    $found=Native-Event 'file.discovered' @{path=$Slot.media.path;media_file_id=$Slot.media.id}
    $start=Native-Event 'task.started' @{type='scrape';task_id=$Slot.scrape.id}
    $Slot.scrape.started_at=$script:now.ToString('o')
    $Slot.scrape.status='running'
    if ($Duplicate) { Run-Intake $false @($found,$found,$start,$start) }
    else { Run-Intake $false @($found,$start) }
}
function Get-ThunderVideos($Key='') {
    $script:bridgeProofs.Values | Where-Object { (!$Key -or $_.key -eq $Key) -and $_.complete }
}
function Get-ReconciledVideos($Key='') {
    $script:receipts.Values | Where-Object { (!$Key -or $_.key -eq $Key) -and $_.complete }
}
function Assert-PublishedFile($Path) {
    if ($Scenario -eq 'emby-queue' -and $Path -in $script:virtualPaths) { return $Path }
    Assert ([IO.File]::Exists($Path) -and $Path.StartsWith($settings.libraryRoot+'\')) 'not a fixture publication'
    $Path
}
function Add-LibraryRefresh($Video,$Tracks,$Group,$Defer,$Title,$Poster,$Key) {
    [void](Assert-PublishedFile $Video)
    $script:embyPending[$Video]=@{key=$Key;title=$Title;poster=$Poster}
}
function Get-EmbyIdentity { if (!$script:embyDown) { $settings.embyServerId } }
function Confirm-LibraryEntries($Entries) {
    foreach ($entry in $Entries) { @{entry=$entry.id;item='17'} }
}
function Request-Emby($Path,$Method) {
    $script:requests.Add("$Method $Path")
    if ($Path -like '/Items?Ids=*') {
        $title=if ($script:oldPoster) { 'movie' } else { 'Fixture metadata' }
        return @{Content=(ConvertTo-Json -Compress @{Items=@(@{Path=$script:virtualPaths[0];Name=$title})})}
    }
    if ($Path -eq '/Items/17/Images') {
        $image=if ($script:oldPoster) { 'unrelated' } else { $script:virtualPaths[1] }
        return @{Content=(ConvertTo-Json -Compress -InputObject @(@{ImageType='Primary';Path=$image}))}
    }
    if ($Method -eq 'POST' -and $Path.StartsWith('/Items/17/Refresh?')) {
        $script:oldPoster=$false
        return @{StatusCode=204}
    }
    throw "Unexpected Emby route $Path"
}
function Invoke-EmbyFixture {
    if ($script:embyDown) { return }
    foreach($path in @($script:embyPending.Keys)) {
        $job=$script:embyPending[$path]
        if (!$script:embyItems[$path]) { $script:embyItems[$path]=@{id=$script:embyItems.Count+1} }
        $script:embyItems[$path].title=$job.title
        $script:embyPending.Remove($path)
    }
}
function Add-Proof($Name,$Provider,[string]$Source='',[bool]$Valid=$true) {
    $script:seq++
    if (!$Source) {
        $dir=if ($Provider -eq 'thunder') { Join-Path $settings.thunderRoot 'Completed' } else { $settings.completedRoot }
        $Source=Join-Path $dir "$Name.asset"
        [IO.File]::WriteAllText($Source,"fixture $Name")
    }
    if (!$script:identities[$Source]) { $script:identities[$Source]=[string]$script:seq }
    $mtime=([IO.File]::GetLastWriteTimeUtc($Source).ToFileTimeUtc()-116444736000000000L)*100L
    $h=$script:seq.ToString('x40')
    $r=@{source=$Source;provider=$Provider;fileId=$script:identities[$Source];mtime=$mtime;size=(Get-Item -LiteralPath $Source).Length;
        key="$h-0";hash=$h;hostJob="fixture-$script:seq";complete=$Valid;verifiedUtc=$script:now.ToString('o');
        thunderTaskId=if ($Provider -eq 'local-file') { '' } else { "native-$script:seq" }}
    $bucket=if ($Provider -eq 'thunder') { $script:bridgeProofs } else { $script:receipts }
    $bucket[$r.key]=$r
    return $r
}
function Run-Intake([bool]$Discover=$false,[object[]]$Events=@()) {
    [void](Invoke-DownloadIntake @('.asset') -Discover:$Discover -AmaneEvents $Events)
    $script:now=$script:now.AddSeconds(1)
}
function Complete-Scrape($Proof,[bool]$Success=$true) {
    $slot=$script:native[$Proof.key]
    $task=$slot.scrape
    if (!$task.started_at) { $task.started_at=$script:now.AddSeconds(-1).ToString('o') }
    $task.finished_at=$script:now.ToString('o')
    if (!$Success) { $task.status='failed'; $task.error='source unavailable'; return }
    $task.status='done'; $task.result=@{metadata_id=9}
    $slot.media.metadata_id=9
    $slot.organize=New-FixtureTask 'organize' @{library_id=2;media_file_ids=@($slot.media.id)} $task.id
    $slot.organize.link_key="organize:$($slot.media.id)"
}
function Complete-Organize($Proof) {
    $row=(Read-State $journal)[$Proof.key]
    $task=$script:native[$Proof.key].organize
    $link=Invoke-IntakeLink $row.stagePath $row.target 'link' $row.fileId
    Assert ($link -in 'linked','same') 'organizer wrote a different file'
    [IO.File]::WriteAllText([IO.Path]::ChangeExtension($row.target,'.nfo'),'<movie><title>Fixture metadata</title></movie>')
    [IO.File]::WriteAllText((Join-Path ([IO.Path]::GetDirectoryName($row.target)) 'poster.jpg'),'fixture poster marker')
    $task.status='done'; $task.result=@{organized=1;failed=0;conflicted=0}
    $task.started_at=$script:now.ToString('o')
    $task.finished_at=$script:now.ToString('o')
}
$script:now=[DateTimeOffset]::UtcNow
$script:high=100
$script:seq=0
$script:native=@{}
$script:tasks=@{}
$script:mediaCounter=0
$script:bridgeProofs=@{}
$script:receipts=@{}
$script:identities=@{}
$script:embyPending=@{}
$script:embyItems=@{}
$script:calls=[Collections.Generic.List[hashtable]]::new()
$script:requests=[Collections.Generic.List[string]]::new()
$script:automation='scrape'
$script:extensions=@('.mp4','.mkv','.avi','.mov','.m4v','.webm','.ts','.m2ts','.wmv','.flv','.iso','.strm')
$journal=Join-Path $stateRoot 'download-intake.json'
Save-State (Join-Path $stateRoot 'download-intake-config.json') $config
if ($Scenario -eq 'format-gap') {
    $script:extensions=@('.mp4','.mkv','.avi','.mov','.ts','.wmv','.flv','.iso','.strm')
    $file=Add-Proof 'format' 'thunder'
    Run-Intake $true
    $row=(Read-State $journal)[$file.key]
    Assert (![IO.File]::Exists($row.stagePath) -and $row.retryState -eq 'NEEDS_ATTENTION' -and
        $row.lastFailureReason -match '\.m2ts' -and $row.lastFailureReason -match '\.webm' -and
        $row.lastFailureReason -match '\.m4v' -and !$script:calls.Count) 'extension coverage failure did not prevent staging'
    return
}
if ($Scenario -eq 'retry-plan-resume') {
    $sim=Read-State (Join-Path $stateRoot 'retry-plan.json')
    Assert ($sim.pid -ne $PID) 'retry was not tested in a new process'
    $file=$sim.proof
    $script:bridgeProofs[$file.key]=$file
    $script:identities[$file.source]=$file.fileId
    $script:amaneDown=$true
    $row=(Read-State $journal)[$file.key]
    $expected=$row.nextRetryAt
    $script:now=([DateTimeOffset]$expected).AddSeconds(-5)
    Run-Intake
    Assert ((Read-State $journal)[$file.key].retryCount -eq 1) 'not due retry ran after restart'
    for ($i=0; $i -lt 12; $i++) {
        $script:now=$script:now.AddMinutes(8)
        Run-Intake
    }
    $settled=(Read-State $journal)[$file.key]
    Assert ($settled.retryState -eq 'NEEDS_ATTENTION' -and !$settled.scheduleUtc -and !$settled.nextRetryAt -and
        $settled.retryCount -eq 6 -and !$script:calls.Count) 'persistent retries did not stop at the bound'
    ConvertTo-Json -Compress @{case=$Scenario;originalDue=$expected;retries=$settled.retryCount;settled=$settled.retryState}
    return
}
if ($Scenario -eq 'native-contract') {
    $file=Add-Proof 'native' 'thunder'
    Run-Intake $true
    $saved=(Read-State $journal)[$file.key]
    Assert ($saved.stagePath -and [IO.File]::Exists($saved.stagePath) -and !$script:calls.Count) 'native SCRAPE library did not stage without POST'
    return
}
if ($Scenario -in 'restart-resume','unicode-resume') {
    $sim=Read-State (Join-Path $stateRoot 'fixture-native.json')
    Assert ($sim.pid -ne $PID) 'test did not start a different Windows process'
    $script:tasks=$sim.tasks
    $script:native=$sim.native
    $script:identities=$sim.identities
    $script:bridgeProofs=$sim.proofs
    $script:now=([DateTimeOffset]$sim.at).AddSeconds(60)
    Run-Intake $false @(@{type='connection.ready';timestamp=$script:now.ToString('o')})
    Run-Intake
    $row=(Read-State $journal).Values | Select-Object -First 1
    Assert ($row.stage -eq 'done' -and $row.scrapeId -and $row.organizeId -and !$script:calls.Count) 'new process lost native tasks'
    ConvertTo-Json -Compress @{firstPid=$sim.pid;secondPid=$PID;nativeScrape=$row.scrapeId;nativeOrganize=$row.organizeId}
    return
}
if ($Scenario -eq 'emby-queue') {
    $script:virtualPaths=@((Join-Path $config.publishRoot 'movie.mp4'),(Join-Path $config.publishRoot 'poster.jpg'))
    $video,$poster=$script:virtualPaths
    $script:embyDown=$true
    [void](& $realLibraryAdd $video @() '' $true '' '' 'sample')
    $first=(Get-RefreshState).entries[0].id
    [void](& $realLibraryAdd $video @() '' $true '' '' 'sample')
    Assert ((Get-RefreshState).entries[0].id -eq $first) 'duplicate path changed queue identity'
    $r=Invoke-LibraryRefresh
    Assert ($r.confirmed -eq 0 -and $r.library_refresh_pending) 'offline refresh lost durable work'
    $script:embyDown=$false
    $r=Invoke-LibraryRefresh
    Assert ($r.confirmed -eq 1 -and !$r.library_refresh_pending -and !$script:requests.Count) 'already indexed file was refreshed'
    $script:oldPoster=$true
    [void](& $realLibraryAdd $video @() '' $true 'Fixture metadata' $poster 'sample')
    $r=Invoke-LibraryRefresh
    $hist=(Read-State (Join-Path $stateRoot 'verified-publications.json'))[$video]
    Assert ($r.confirmed -eq 1 -and $hist.item -eq '17' -and $hist.state -eq 'EMBY_INDEXED' -and $hist.metadataConfirmedUtc) 'metadata was not verified on the original item'
    Assert (@($script:requests | Where-Object { $_ -like 'POST *' }).Count -eq 1) 'refresh was not limited to one existing item'
    Save-State $journal @{sample=@{key='sample';provider='local-file';stage='done';target=$video}}
    Run-Intake
    $checked=(Read-State $journal).sample
    Assert ($checked.embyItemId -eq '17' -and $checked.embyConfirmedUtc -and $checked.embyState -eq 'EMBY_INDEXED') 'verified Emby item was not bound to its intake record'
    ConvertTo-Json -Compress @{case=$Scenario;embyItemId=$checked.embyItemId;embyConfirmedUtc=$checked.embyConfirmedUtc;refreshes=1}
    return
}
$provider=switch ($Scenario) {
    'external' {'native-thunder'}
    'local' {'local-file'}
    default {'thunder'}
}

$name=if ($Scenario -in 'unicode','unicode-collision') { ('中文-Caf'+[char]0x0065+[char]0x0301) } else { 'source' }
$file=Add-Proof $name $provider
if ($Scenario -eq 'retry-plan') {
    $script:amaneDown=$true
    Run-Intake $true
    $row=(Read-State $journal)[$file.key]
    Assert ($row.retryState -eq 'RETRY_PENDING' -and $row.nextRetryAt -and $row.retryReason -and
        $row.lastFailureReason -and $row.retryCount -eq 1 -and !$row.originalTaskTerminated) 'first transient failure lacks a durable retry plan'
    Save-State (Join-Path $stateRoot 'retry-plan.json') @{pid=$PID;proof=$file}
    return
}
if ($Scenario -eq 'legacy') {
    $file.stage='organize'
    $file.organizeId=988
    $file.target=Join-Path (Join-Path $config.publishRoot $file.key) 'source.asset'
    [void](Invoke-IntakeLink $file.source $file.target 'link' $file.fileId)
    Save-State $journal @{$file.key=$file}
    Run-Intake
    $legacy=(Read-State $journal)[$file.key]
    Assert ($legacy.stage -eq 'done' -and $legacy.organizeId -eq 988 -and
        $legacy.integrityState -eq 'FILE_VERIFIED' -and $script:calls.Count -eq 0) 'legacy migration duplicated work or failed to recover'
    return
}
if ($Scenario -eq 'missing-event') {
    Run-Intake
    Assert ($script:calls.Count -eq 0 -and !(Read-State $journal)) 'undiscovered work executed without signal'
}
if ($Scenario -eq 'incomplete') {
    $file.complete=$false
    Run-Intake $true
    Assert ($script:calls.Count -eq 0 -and (Read-State $journal).Count -eq 0) 'proceeded without completion proof'
    return
}
if ($Scenario -eq 'amane-down') { $script:amaneDown=$true }
if ($Scenario -eq 'policy') { $script:automation='none' }
Run-Intake $true
$row=(Read-State $journal)[$file.key]
if ($Scenario -in 'amane-down','policy') {
    Assert ($script:calls.Count -eq 0 -and !$row.publicationState -and $row.partialState -eq 'PARTIAL_FAIL' -and
        ![IO.File]::Exists($row.stagePath)) 'unsafe or unconfirmed library staged or published'
    if ($Scenario -eq 'policy') { return }
    $script:amaneDown=$false
    $script:now=$script:now.AddMinutes(3)
    Run-Intake
    $row=(Read-State $journal)[$file.key]
}
Assert ([IO.File]::Exists($row.stagePath) -and !$script:calls.Count) 'normal intake failed to stage without Amane writes'
if ($Scenario -eq 'staged-down') {
    $script:amaneDown=$true
    $script:now=$script:now.AddSeconds(35)
    Run-Intake
    $down=(Read-State $journal)[$file.key]
    Assert ([IO.File]::Exists($down.stagePath) -and ![IO.File]::Exists($down.target) -and
        $down.retryState -eq 'RETRY_PENDING' -and $down.nextRetryAt -and !$script:calls.Count) 'staged outage did not preserve the only link and durable plan'
    $script:amaneDown=$false
    $script:now=$script:now.AddMinutes(2)
}
if ($Scenario -in 'cross-source','content-alias','duplicate') {
    if ($Scenario -eq 'cross-source') { [void](Add-Proof 'other' 'local-file' $file.source) }
    if ($Scenario -eq 'content-alias') {
        $copy=Join-Path $settings.completedRoot 'copy.asset'
        [IO.File]::Copy($file.source,$copy)
        [void](Add-Proof 'copy' 'local-file' $copy)
    }
    Run-Intake $true
    $rows=Read-State $journal
    Assert (@($rows.Values | Where-Object { !$_.intakeAliasOf }).Count -eq 1 -and !$script:calls.Count) 'duplicate created work'
    if ($Scenario -ne 'duplicate') {
        Assert (@($rows.Values | Where-Object intakeAliasOf -eq $file.key).Count -eq 1) 'alias is not durable'
    }
}
if ($Scenario -in 'lost-scan','lost-scrape') {
    if ($Scenario -eq 'lost-scan') { $script:lose='refresh' }
    $script:now=$script:now.AddSeconds(125)
    Run-Intake
    $slot=$script:native[$file.key]
    if ($Scenario -eq 'lost-scan') {
        $script:now=$script:now.AddMinutes(3)
        Run-Intake
        Assert ($script:calls.Count -eq 1 -and !(Read-State $journal)[$file.key].compensationScanId) 'uncertain compensation was repeated'
        [void](Start-FixtureScrape $slot)
    } else {
        $script:lose='scrape'
        $script:now=$script:now.AddSeconds(31)
        Run-Intake
        $after=(Read-State $journal)[$file.key]
        Assert ($script:calls.Count -eq 2 -and $slot.scrape.id) "one scoped compensation did not reach its native receipt (state=$($after.stage) media=$($after.mediaId) retry=$($after.lastFailureReason))"
    }
} else {
    $slot=Register-FixtureNative $row
}
if ($Scenario -in 'unicode','unicode-collision') {
    $normalized=$row.stagePath.Normalize([Text.NormalizationForm]::FormC)
    if ($Scenario -eq 'unicode-collision') {
        [IO.File]::WriteAllText($normalized,'distinct normalization collision')
        $script:identities[$normalized]='different-file-id'
        $slot.media.path=$normalized
        Notify-FixtureStart $slot $true
        $held=(Read-State $journal)[$file.key]
        Assert ($held.retryState -eq 'NEEDS_ATTENTION' -and !$held.mediaId -and !$held.publicationState -and
            !$script:calls.Count) 'normalized key matched an unrelated physical file'
        return
    }
    $slot.media.path=$normalized.Replace('\','/').ToUpperInvariant()
    Notify-FixtureStart $slot $true
    $bound=(Read-State $journal)[$file.key]
    Assert ($bound.scrapeId -eq $slot.scrape.id -and $bound.stagePath -ceq $row.stagePath -and
        $bound.nativeDiscoveredUtc -and !$script:calls.Count) 'replayed NFC path failed to bind the original NFD hardlink'
    Assert ($bound.stageAssociationKey.IsNormalized([Text.NormalizationForm]::FormC) -and
        !$bound.stagePath.IsNormalized([Text.NormalizationForm]::FormC)) 'journal lost the original NTFS name or canonical key'
    ConvertTo-Json -Compress @{case=$Scenario;mediaId=$bound.mediaId;scrape=$bound.scrapeId;
        storedKeyIsNfc=$bound.stageAssociationKey.IsNormalized();diskPathIsNfc=$bound.stagePath.IsNormalized();postCount=$script:calls.Count}
    Complete-Scrape $file
    Complete-Organize $file
    Save-State (Join-Path $stateRoot 'fixture-native.json') @{pid=$PID;tasks=$script:tasks;native=$script:native;
        identities=$script:identities;proofs=$script:bridgeProofs;at=$script:now.ToString('o')}
    return
}
if ($Scenario -eq 'fairness') {
    1..14 | ForEach-Object { [void](Add-Proof "new-$_" 'thunder') }
    $event=Native-Event 'file.discovered' @{path=$slot.media.path;media_file_id=$slot.media.id}
    Run-Intake $true @($event)
    $rows=Read-State $journal
    $old=$rows[$file.key]
    $staged=@($rows.Values | Where-Object stagePath).Count
    Assert ($old.scrapeId -eq $slot.scrape.id -and $staged -eq 1) "ready old item was starved (state=$($old.stage) media=$($old.mediaId) scrape=$($old.scrapeId) staged=$staged)"
    return
}
if ($Scenario -eq 'conflict') {
    $extra=New-FixtureTask 'scrape' @{media_file_id=$slot.media.id}
    Notify-FixtureStart $slot $true
    $conflicted=(Read-State $journal)[$file.key]
    Assert ($conflicted.retryState -eq 'RETRY_PENDING' -and !$conflicted.publicationState -and !$script:calls.Count) 'double root acted as a unique chain'
    return
}
if ($Scenario -eq 'concurrent') {
    $second=Add-Proof 'parallel' 'native-thunder'
    Run-Intake $true
    $other=Register-FixtureNative ((Read-State $journal)[$second.key])
    Notify-FixtureStart $other
    Complete-Scrape $second
    Complete-Organize $second
    $finished=Native-Event 'task.completed' @{type='organize';task_id=$other.organize.id}
    Run-Intake $false @($finished)
    Run-Intake
    Assert ((Read-State $journal)[$second.key].stage -eq 'done') 'an independent media item could not finish'
}
if ($Scenario -eq 'detail-lag') { $script:detailLag=[string]$slot.scrape.id }
if ($Scenario -notin 'missing-event','reconnect','lost-scrape') {
    Notify-FixtureStart $slot ($Scenario -eq 'duplicate')
} elseif ($Scenario -eq 'reconnect') {
    Run-Intake $false @(@{type='connection.lost';timestamp=$script:now.ToString('o')})
}
if ($Scenario -eq 'detail-lag') {
    $script:now=$script:now.AddMinutes(3)
    Run-Intake
}
if ($Scenario -eq 'progress') {
    Run-Intake $false @((Native-Event 'task.progress' @{task_id=$slot.scrape.id;current=2;total=3;message='fixture'}))
    Assert ((Read-State $journal)[$file.key].nativeProgress.current -eq 2) 'native progress did not reach the persistent item'
}
if ($Scenario -eq 'scrape-failed') {
    Complete-Scrape $file $false
    $failed=Native-Event 'task.failed' @{type='scrape';task_id=$slot.scrape.id}
    Run-Intake $false @($failed)
    Run-Intake
    Invoke-EmbyFixture
    $stored=(Read-State $journal)[$file.key]
    Assert ($stored.nativeFailureReason -eq 'source unavailable' -and $stored.publicationState -eq 'PUBLISHED' -and
        $stored.metadataState -ne 'METADATA_READY' -and $script:embyItems.Count -eq 1 -and !$script:calls.Count) 'terminal failure did not safely fall back'
    Assert ($stored.retryState -eq 'NEEDS_ATTENTION' -and !$stored.nextRetryAt -and !$stored.scheduleUtc -and
        $stored.originalTaskTerminated -and $stored.originalAmaneTaskId -eq $slot.scrape.id) 'terminal scrape was not held for human review'
}
Complete-Scrape $file
if ($Scenario -eq 'organize-receipt') {
    Run-Intake $false @((Native-Event 'task.completed' @{type='scrape';task_id=$slot.scrape.id}))
    $partial=(Read-State $journal)[$file.key]
    Assert ($partial.stage -eq 'organize' -and $partial.organizeId -and !$partial.firstPublishedUtc) 'native organize was not tracked'
}
if ($Scenario -eq 'organize-failed') {
    $slot.organize.status='failed'
    $slot.organize.error='fixture organization failure'
    Run-Intake $false @((Native-Event 'task.failed' @{type='organize';task_id=$slot.organize.id}))
    $stored=(Read-State $journal)[$file.key]
    Assert ($stored.nativeFailureReason -eq 'fixture organization failure' -and !$stored.publicationState -and !$script:calls.Count) 'failed organizer was hidden or published'
    return
}
Complete-Organize $file
if ($Scenario -eq 'restart') {
    Save-State (Join-Path $stateRoot 'fixture-native.json') @{pid=$PID;tasks=$script:tasks;native=$script:native;
        identities=$script:identities;proofs=$script:bridgeProofs;at=$script:now.ToString('o')}
    return
}
if ($Scenario -eq 'emby-down') { $script:embyDown=$true }
if ($Scenario -eq 'lost-scrape') {
    $plan=(Read-State $journal)[$file.key].nextRetryAt
    if ($plan) { $script:now=[DateTimeOffset]$plan }
}
if ($Scenario -in 'missing-event','reconnect','lost-scrape') {
    Run-Intake $false @(@{type='connection.ready';timestamp=$script:now.ToString('o')})
} else {
    Run-Intake $false @((Native-Event 'task.completed' @{type='organize';task_id=$slot.organize.id}))
}
Run-Intake
Invoke-EmbyFixture
if ($Scenario -eq 'emby-down') {
    Assert ($script:embyItems.Count -eq 0 -and $script:embyPending.Count -eq 1) 'Emby outage lost durable work'
    $script:embyDown=$false
    Invoke-EmbyFixture
}
Run-Intake $true
$row=(Read-State $journal)[$file.key]
Assert ($row.metadataState -eq 'METADATA_READY' -and $row.organizationState -eq 'ORGANIZATION_COMPLETE') "metadata not verified (state=$($row.stage) media=$($row.mediaId) scrape=$($row.scrapeId) organize=$($row.organizeId) retry=$($row.lastFailureReason))"
$expected=if ($Scenario -eq 'concurrent') { 2 } else { 1 }
Assert ($row.scrapeId -eq $slot.scrape.id -and $row.organizeId -eq $slot.organize.id -and $script:embyItems.Count -eq $expected) 'missing ownership or unique Emby item'
Assert ((Invoke-IntakeLink $file.source $row.target 'check' $file.fileId) -eq 'same') 'source identity changed'
if ($Scenario -notin 'lost-scan','lost-scrape') { Assert (!$script:calls.Count) 'normal ingestion posted a task' }
if ($Scenario -eq 'removed') {
    Run-Intake $false @((Native-Event 'file.removed' @{path=$slot.media.path;media_file_id=$slot.media.id}))
    Assert ((Read-State $journal)[$file.key].nativeRemovedUtc -and !$script:calls.Count) 'file removal was not tracked safely'
}
if ($Scenario -eq 'content-alias') {
    $rows=Read-State $journal
    $rows.Remove($file.key)
    Save-State $journal $rows
    Save-State (Join-Path $stateRoot 'film-removals.json') @{$file.key=@{hash=$file.hash}}
    Run-Intake $true
    Assert ((Read-State $journal).Count -eq 1 -and !$script:calls.Count) 'alias re-entered intake after canonical removal'
}
ConvertTo-Json -Compress @{case=$Scenario;stage=$row.stage;scrape=$row.scrapeId;organize=$row.organizeId;
    linkUtc=$row.stageLinkedUtc;fileDiscoveredUtc=$row.nativeDiscoveredUtc;scrapeStartedUtc=$row.scrapeStartedUtc;
    scrapeFinishedUtc=$row.scrapeFinishedUtc;organizeStartedUtc=$row.organizeStartedUtc;
    organizeFinishedUtc=$row.organizeFinishedUtc;embyCount=$script:embyItems.Count;postCount=$script:calls.Count}
