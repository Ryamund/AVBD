#Requires -Version 7.4
param(
    [ValidateSet('get-status','start-workbench','stop-workbench','start-viewing','stop-viewing','stop-all',
        'cancel-avbd-task','avbd-task-cancellation','enqueue-refresh','retry-refresh','cancel-confirmation','publish-sintel-subtitles','store-emby-key','resource-status','thunder-pair','thunder-tasks','processing-tasks','retry-processing','classify-file','recover-film','import-local','film-deletion')]
    [string]$Action = 'get-status',
    [string]$MediaPath,
    [string]$TaskKey,
    [string]$CommandId,
    [string]$TaskGeneration='legacy-1',
    [ValidateSet('check','register','picker','folder','scrape','emby','library','organize','archive','remove')][string]$Recovery,
    [ValidateSet('list','delete','records','confirm','resume','status','batch-delete','batch-records','batch-confirm','batch-resume','batch-status','batch-pause')][string]$Deletion,
    [string]$FilmNumber,
    [ValidateSet('AVdb','Amane','入库监控','迅雷桥接','WSL/Docker')][string]$StopComponent,
    [ValidateSet('th','local')][string]$Provider,
    [string]$TaskHash,
    [string]$ExpectedHash,
    [ValidateSet('main','extra','review')][string]$Decision,
    [string[]]$SubtitlePath = @(),
    [string]$LibraryId,
    [ValidateSet('A','B')][string]$Mode = 'B',
    [switch]$Library
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$OutputEncoding = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $OutputEncoding
$env:WSL_UTF8 = '1'
$settingsBytes = [IO.File]::ReadAllBytes((Join-Path $PSScriptRoot 'settings.json'))
$loadedSettingsHash = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($settingsBytes))
$settings = [Text.Encoding]::UTF8.GetString($settingsBytes).TrimStart([char]0xfeff) | ConvertFrom-Json -AsHashtable
$script:runtimeRoot = $PSScriptRoot
$stateRoot = $settings.state
$stateLog = Join-Path $stateRoot 'logs'
$stateFile = Join-Path $stateRoot 'library-refresh.json'
$embyKey = Join-Path $stateRoot 'emby-api-key.dpapi'
$script:operation = ''

function Fail([string]$Message) { throw [InvalidOperationException]::new($Message) }

function Enter-ProjectLock([string]$Name, [int]$Seconds = 2) {
    $until = [DateTimeOffset]::UtcNow.AddSeconds($Seconds)
    do {
        try { return [IO.File]::Open((Join-Path $stateRoot "$Name.lock"), 'OpenOrCreate', 'ReadWrite', 'None') }
        catch [IO.IOException] { Start-Sleep -Milliseconds 150 }
    } while ([DateTimeOffset]::UtcNow -lt $until)
    Fail "[LOCKED] $Name 正在执行，请等待当前操作结束。"
}

function Write-Log([string]$Component, [string]$Message) {
    $file = Join-Path $stateLog ((Get-Date -Format yyyy-MM-dd) + '.jsonl')
    $entry = [ordered]@{ at = [DateTimeOffset]::Now.ToString('o'); operation = $script:operation;
        component = $Component; message = $Message }
    $writerLock = Enter-ProjectLock 'logs' 4
    try { [IO.File]::AppendAllText($file, (($entry | ConvertTo-Json -Compress) + [Environment]::NewLine)) }
    finally { $writerLock.Dispose() }
}

function Read-State([string]$Path) {
    if ([IO.File]::Exists($Path)) {
        $stream = [IO.File]::Open($Path,'Open','Read',([IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete))
        $reader = [IO.StreamReader]::new($stream)
        try { return $reader.ReadToEnd() | ConvertFrom-Json -AsHashtable -Depth 20 }
        finally { $reader.Dispose() }
    }
    return $null
}

function Save-State([string]$Path, $Value) {
    $temp = $Path + '.' + [Guid]::NewGuid().ToString('N') + '.tmp'
    try {
        [IO.File]::WriteAllText($temp, (ConvertTo-Json -InputObject $Value -Depth 20 -Compress))
        for ($attempt=0; ; $attempt++) {
            try { [IO.File]::Move($temp, $Path, $true); break }
            catch {
                $cause=$_.Exception.GetBaseException()
                $code=$cause.HResult -band 65535
                if ($code -notin 5,32,33 -or $attempt -ge 8) {
                    Fail "[STATE] 无法原子更新 $([IO.Path]::GetFileName($Path))（系统错误 $code），已保留原状态。"
                }
                Start-Sleep -Milliseconds 90
            }
        }
    } finally {
        if ([IO.File]::Exists($temp)) { [IO.File]::Delete($temp) }
    }
}

function Set-ModeEvent([string]$Name, [string]$State, [string]$Message) {
    Save-State (Join-Path $stateRoot "mode-$Name.json") ([ordered]@{
        state = $State; message = $Message; operation = $script:operation;
        owner = $PID; ownerStart = (Get-Process -Id $PID).StartTime.ToUniversalTime().Ticks
        failedComponents = if ($Name -eq 'A' -and $State -eq 'STOP_FAILED') { $script:stopFailures } else { @{} }
    })
    Write-Log $Name $Message
}

function Get-ModeEvent([string]$Name) {
    $entry = Read-State (Join-Path $stateRoot "mode-$Name.json")
    if ($entry -and $entry.state -in @('STARTING','STOPPING','WAITING_FOR_USER_CONFIRMATION')) {
        $owner = Get-Process -Id $entry.owner -ErrorAction SilentlyContinue
        if (!$owner -or $owner.StartTime.ToUniversalTime().Ticks -ne $entry.ownerStart) { return $null }
    }
    return $entry
}

function Write-ProcessingDiagnostic([string]$File, [string[]]$Arguments, [int]$ExitCode, [string]$Stdout, [string]$Stderr) {
    $id = [Guid]::NewGuid().ToString('N')
    $record = [ordered]@{ id = $id; at = [DateTimeOffset]::UtcNow.ToString('o');
        action = 'processing-tasks'; executable = $File; arguments = $Arguments;
        workingDirectory = [Environment]::CurrentDirectory; exitCode = $ExitCode; stdout = $Stdout; stderr = $Stderr }
    # Keep raw diagnostics in the existing local state/logs protection boundary, never in UI feedback.
    $stream = [IO.File]::Open((Join-Path $stateLog "processing-tasks-$id.json"), 'CreateNew', 'Write', 'None')
    $writer = [IO.StreamWriter]::new($stream, [Text.UTF8Encoding]::new($false))
    try { $writer.Write((ConvertTo-Json -InputObject $record -Depth 6)) }
    finally { $writer.Dispose() }
    return $id
}

function Invoke-Native([string]$File, [string[]]$Arguments, [int]$Seconds = 15, [int[]]$Accept = @(0), [switch]$ProcessingTasks) {
    $opts = [Diagnostics.ProcessStartInfo]::new($File)
    $opts.UseShellExecute = $false
    $opts.CreateNoWindow = $true
    $opts.RedirectStandardOutput = $true
    $opts.RedirectStandardError = $true
    $opts.StandardOutputEncoding = [Text.Encoding]::UTF8
    foreach ($item in $Arguments) { $opts.ArgumentList.Add($item) }
    $process = [Diagnostics.Process]::Start($opts)
    try {
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        if (!$process.WaitForExit($Seconds * 1000)) {
            # Only the bounded CLI query or client is ended here.
            try { $process.Kill(); [void]$process.WaitForExit(2000) } catch {}
            Fail "[TIMEOUT] $([IO.Path]::GetFileName($File)) 在 $Seconds 秒内未应答。"
        }
        if ($process.ExitCode -notin $Accept) {
            if ($ProcessingTasks) {
                $diagnostic = 'unavailable'
                try {
                    [void][Threading.Tasks.Task]::WhenAll([Threading.Tasks.Task[]]@($stdout,$stderr)).WaitAsync([TimeSpan]::FromSeconds(4)).GetAwaiter().GetResult()
                    $diagnostic = Write-ProcessingDiagnostic $File $Arguments $process.ExitCode $stdout.GetAwaiter().GetResult() $stderr.GetAwaiter().GetResult()
                } catch { }
                Fail "[PROCESSING] 任务列表加载失败（Python 退出码 $($process.ExitCode)；诊断 ID $diagnostic）。"
            }
            Fail "[CLI] $([IO.Path]::GetFileName($File)) 返回退出码 $($process.ExitCode)。"
        }
        try { [void][Threading.Tasks.Task]::WhenAll([Threading.Tasks.Task[]]@($stdout,$stderr)).WaitAsync([TimeSpan]::FromSeconds(4)).GetAwaiter().GetResult() }
        catch [TimeoutException] { Fail "[TIMEOUT] $([IO.Path]::GetFileName($File)) 输出未在进程退出后关闭。" }
        $output = $stdout.GetAwaiter().GetResult()
        if ($output.Contains([char]0)) { $output = $output.Replace([string][char]0, '') }
        return $output.Trim([char]0xFEFF).Trim()
    } finally { $process.Dispose() }
}

function Invoke-Ubuntu([string[]]$Arguments, [int]$Seconds = 15, [int[]]$Accept = @(0)) {
    Get-WorkbenchWsl
    Invoke-Native "$env:windir\System32\wsl.exe" (@('-d',$settings.wsl,'-u','root','--exec') + $Arguments) $Seconds $Accept
}

function Wait-For([string]$Component, [int]$Seconds, [scriptblock]$Probe) {
    $until = [DateTimeOffset]::UtcNow.AddSeconds($Seconds)
    do {
        if (& $Probe) { return }
        Start-Sleep -Milliseconds 600
    } while ([DateTimeOffset]::UtcNow -lt $until)
    Fail "[TIMEOUT] $Component 在 $Seconds 秒内未达到目标状态。"
}

function Request-Local([string]$Base, [string]$Path, [string]$Method = 'GET',
    [hashtable]$Headers = @{}, $Body, [string]$ContentType = 'application/json',
    [Microsoft.PowerShell.Commands.WebRequestSession]$Session, [int]$Seconds = 4) {
    $opts = @{ Uri = $Base + $Path; Method = $Method; Headers = $Headers; TimeoutSec = $Seconds;
        NoProxy = $true; SkipHttpErrorCheck = $true; MaximumRedirection = 0; ErrorAction = 'Stop' }
    if ($null -ne $Body) {
        $opts.ContentType = $ContentType
        $opts.Body = if ($ContentType -eq 'application/json') { $Body | ConvertTo-Json -Depth 12 -Compress } else { $Body }
    }
    if ($Session) { $opts.WebSession = $Session }
    return Invoke-WebRequest @opts
}

function Probe-Http([string]$Base, [string]$Path) {
    try { return [int](Request-Local $Base $Path).StatusCode } catch { return 0 }
}

function Assert-Http($Response, [int[]]$Codes, [string]$Component, [string]$Purpose) {
    if ([int]$Response.StatusCode -notin $Codes) {
        Fail "[$Component] $Purpose 返回 HTTP $($Response.StatusCode)。"
    }
}

function Get-ExactProcess([string]$Executable) {
    $name = [IO.Path]::GetFileName($Executable)
    Get-CimInstance Win32_Process -Filter "Name='$name'" | Where-Object { $_.ExecutablePath -eq $Executable }
}

function Start-OwnedProcess([string]$Executable, [string[]]$Arguments, [hashtable]$Environment = @{}) {
    if (![IO.File]::Exists($Executable)) { Fail "[FILE] 缺少程序 $Executable。" }
    if (!('AvbdDetachedProcess' -as [type])) {
        Add-Type -Path (Join-Path $script:runtimeRoot 'AvbdDetachedProcess.cs')
    }
    return [AvbdDetachedProcess]::Start($Executable, $Arguments, $Environment)
}

function Get-WslRunning {
    $list = Invoke-Native "$env:windir\System32\wsl.exe" @('--list','--running','--quiet') 7
    return (($list -split '\r?\n' | ForEach-Object Trim) -contains $settings.wsl)
}

function Open-WorkbenchReadLock {
    try { return [IO.File]::Open((Join-Path $stateRoot 'mode-A.lock'),'OpenOrCreate','Read','Read') }
    catch [IO.IOException] { return $null }
}

function Get-Listener([int]$Port, [int]$OwnerId = 0, [string]$Address = '') {
    Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Where-Object {
        (!$OwnerId -or $_.OwningProcess -eq $OwnerId) -and (!$Address -or $_.LocalAddress -eq $Address)
    }
}

function Get-DesktopOwners {
    $embyFlag = '(?i)(?:^|\s)"?-programdata"?\s+"?' + [regex]::Escape($settings.embyData) + '"?(?=\s|$)'
    $amane = @(Get-ExactProcess $settings.amaneExe)
    $desktop = @(Get-ExactProcess $settings.amaneDesktopExe)
    $emby = @(Get-ExactProcess $settings.embyExe | Where-Object CommandLine -Match $embyFlag)
    return @{ amane = $amane; amaneDesktop = $desktop; emby = $emby }
}

function Get-Secret([string]$Path) {
    Add-Type -AssemblyName System.Security.Cryptography.ProtectedData
    $blob = [IO.File]::ReadAllBytes($Path)
    $raw = [Security.Cryptography.ProtectedData]::Unprotect($blob, $null, 'CurrentUser')
    try { return [Text.Encoding]::UTF8.GetString($raw).Trim() } finally { [Array]::Clear($raw) }
}

function Get-SafeError($ErrorRecord) {
    $message = $ErrorRecord.Exception.Message
    if ($message -match '^\[[A-Z][A-Z0-9-]+\] ') { return $message }
    return "操作失败（$($ErrorRecord.Exception.GetType().Name)，位置 $($ErrorRecord.InvocationInfo.ScriptLineNumber)）。"
}

function Format-StopFailures($Failures) {
    return '[WORKBENCH] '+(@(foreach ($key in $Failures.Keys) { "$key $($Failures[$key])" }) -join ' | ')
}

function Invoke-ModeOperation([string]$Name, [bool]$On, [bool]$AlreadyLocked = $false, [scriptblock]$BeforeDownloader) {
    $lock = if (!$AlreadyLocked) { Enter-ProjectLock "mode-$Name" }
    try {
        if ($Name -eq 'A' -and !$On) {
            $script:stopFailures=[ordered]@{}
            if ($StopComponent) {
                $previous=Get-ModeEvent 'A'
                if ($previous.state -ne 'STOP_FAILED' -or !$previous.failedComponents.Contains($StopComponent)) { return }
                $script:stopFailures=$previous.failedComponents
                try { Stop-WorkbenchStep $StopComponent; $script:stopFailures.Remove($StopComponent) }
                catch { $script:stopFailures[$StopComponent]=Get-SafeError $_ }
                if ($script:stopFailures.Count) { Fail (Format-StopFailures $script:stopFailures) }
                # The last failed dependency cleared. Finish any deferred teardown.
            }
        }
        Set-ModeEvent $Name $(if ($On) {'STARTING'} else {'STOPPING'}) $(if ($On) {'正在启动项目服务。'} else {'正在正常停止项目服务。'})
        if ($Name -eq 'A') { if ($On) { Start-Workbench } else { Stop-Workbench $BeforeDownloader } }
        else { if ($On) { Start-Viewing } else { Stop-Viewing } }
        $message = if ($On) {'真实状态验证通过。'} elseif ($Name -eq 'A' -and $script:thunderNotice) { $script:thunderNotice } else {'项目服务退出已核验。'}
        Set-ModeEvent $Name $(if ($On) {'RUNNING'} else {'OFF'}) $message
    } catch {
        $msg = Get-SafeError $_
        Set-ModeEvent $Name $(if ($On) {'START_FAILED'} else {'STOP_FAILED'}) $msg
        throw
    } finally { if ($lock) { $lock.Dispose() } }
}

. (Join-Path $PSScriptRoot 'Workbench.ps1')
. (Join-Path $PSScriptRoot 'Viewing.ps1')
. (Join-Path $PSScriptRoot 'Library.ps1')
. (Join-Path $PSScriptRoot 'TaskCancellation.ps1')
. (Join-Path $PSScriptRoot 'Intake.ps1')
. (Join-Path $PSScriptRoot 'Thunder.ps1')

if ($Library) { return }
[void][IO.Directory]::CreateDirectory($stateRoot)
[void][IO.Directory]::CreateDirectory($stateLog)
$script:operation = if ($Action -eq 'cancel-avbd-task' -and $CommandId) { $CommandId }
    else { $Action + '-' + [Guid]::NewGuid().ToString('N').Substring(0,8) }
$result = [ordered]@{ success = $true; action = $Action; log = $stateLog; message = ''; data = $null }
try {
    switch ($Action) {
        'cancel-avbd-task' {
            $data=Request-AvbdTaskCancellation $TaskKey $CommandId $TaskGeneration
            $result.data=$data
            $result.message=($data | ConvertTo-Json -Depth 10 -Compress)
        }
        'avbd-task-cancellation' {
            $data=Get-AvbdCancellationProjection $TaskKey $TaskGeneration
            $result.data=$data
            $result.message=($data | ConvertTo-Json -Depth 10 -Compress)
        }
        'film-deletion' {
            $guards=@()
            try {
                if($Deletion -in 'confirm','resume','batch-confirm','batch-resume'){
                    foreach($guardName in 'mode-A','mode-B','manual-film-recovery','download-intake','refresh-worker','library','local-media-worker'){
                        $guards+=Enter-ProjectLock $guardName 8
                    }
                    if($TaskKey -notmatch '^[a-f0-9]{32}$'){Fail '无效事务编号'}
                    $file=if($Deletion.StartsWith("batch-")){"batch-$TaskKey.json"}else{"$TaskKey.json"}
                    $tx=Read-State (Join-Path $stateRoot "film-deletions/$file")
                    if($tx.mode -eq 'delete' -and (Test-Path -LiteralPath $embyKey)){$env:AVBD_REMOVE_EMBY=Get-Secret $embyKey}
                }
                $result.message=Invoke-Native (Get-Command python.exe).Source @('-B',(Join-Path $runtimeRoot 'film_deletion.py'),$Deletion,[string]$TaskKey) 3600
                $response=$result.message|ConvertFrom-Json
                if($response.error -and !$response.id){Fail $response.error}
            }finally{
                Remove-Item Env:AVBD_REMOVE_EMBY -ErrorAction SilentlyContinue
                foreach($guard in $guards){$guard.Dispose()}
            }
        }
        'import-local' {
            $argsLocal=@('-B',(Join-Path $runtimeRoot 'local_media.py'),'enqueue',$MediaPath,'--number',[string]$FilmNumber,'--expected',[string]$ExpectedHash)
            $queued=Invoke-Native (Get-Command python.exe).Source $argsLocal 180 | ConvertFrom-Json
            if($queued.error){Fail "[IMPORT] $($queued.error)"}
            $result.message=$queued.message
        }
        'recover-film' {
            . (Join-Path $runtimeRoot 'Recovery.ps1')
            $result.message=Invoke-FilmRecovery
        }
        'get-status' { $result.data = Get-ProjectStatus }
        'resource-status' { $result.data = Get-ProjectResources }
        'thunder-pair' {
            if (!(Get-ThunderStatus).running) { Fail '[THUNDER] 请先开启工作台 A。' }
            & (Join-Path $runtimeRoot 'thunder\Lab.ps1') -Action Pair -Production | Out-Null
            $result.message='配对码已复制，五分钟内在迅雷微应用中粘贴。'
        }
        'processing-tasks' {
            $argsView=@('-B',(Join-Path $runtimeRoot 'processing_status.py'))
            $th=Get-ThunderStatus
            if($th.running -and $th.online -and !$th.error){
                $summary=@($th.tasks | ForEach-Object {@{hash=$_.infohash;state=$_.state}})
                Save-State (Join-Path $stateRoot 'task-view-thunder.json') $summary
                $argsView+='--live-thunder'
            }
            $result.message=Invoke-Native (Get-Command python.exe).Source $argsView 20 -ProcessingTasks
        }
        'classify-file' {
            Set-FileClassification $TaskKey $Decision
            $result.message='已记录判定；确认的正片在 A 运行时由入库监控重新核验。'
        }
        'retry-processing' {
            if($TaskKey -match '^[a-f0-9]{40,64}-[0-9]+$'){Assert-AvbdTaskNotCancelled $TaskKey}
            if($TaskKey -match '^thunder-([a-f0-9]{40})$'){
                $result.message=& (Join-Path $runtimeRoot 'thunder/Lab.ps1') -Action Retry -Production -TaskHash $Matches[1]
                break
            }
            if($TaskKey -notmatch '^[a-f0-9]{40,64}-[0-9]+$' -or !(Get-LibraryWorker)){Fail '[INTAKE] 请先开启 A 并选择一个失败文件。'}
            $guard=Enter-ProjectLock 'mode-A'
            try {
                $old=Read-State (Join-Path $stateRoot 'download-intake.json')
                if($old[$TaskKey].stage -ne 'error'){Fail '[INTAKE] 只重试失败项。'}
                [void](Invoke-DownloadIntake @('.mp4','.mkv','.avi','.mov','.m4v','.webm','.ts','.m2ts','.wmv') $TaskKey)
                $result.message='已重新核对该文件。'
            } finally {$guard.Dispose()}
        }
        'thunder-tasks' {
            $th=Get-ThunderStatus
            $lines=@(if (!$th.online) { '迅雷微应用离线。请在迅雷「微应用 → 我的应用」打开 AVBD 迅雷桥接。' }
                foreach ($t in $th.tasks) { "$($t.name)  $($t.state)  $($t.downloaded) / $($t.total) B  迅雷 ID $($t.xunlei_id)" })
            $result.message=if($lines.Count){$lines -join [Environment]::NewLine}else{'迅雷已连接，当前没有项目任务。'}
        }
        'start-workbench' { Invoke-ModeOperation 'A' $true }
        'stop-workbench' { Invoke-ModeOperation 'A' $false }
        'start-viewing' { Invoke-ModeOperation 'B' $true }
        'stop-viewing' { Invoke-ModeOperation 'B' $false }
        'stop-all' {
            $first = Enter-ProjectLock 'mode-A'
            $second = $null
            try {
                $second = Enter-ProjectLock 'mode-B'
                $all = @{ errors = [Collections.Generic.List[string]]::new(); triedB = $false }
                $stopB = {
                    $all.triedB = $true
                    try { Invoke-ModeOperation 'B' $false $true }
                    catch { $all.errors.Add("B $(Get-SafeError $_)") }
                }
                try { Invoke-ModeOperation 'A' $false $true $stopB }
                catch { $all.errors.Add("A $(Get-SafeError $_)") }
                if (!$all.triedB) { & $stopB }
                $errors = $all.errors
                if ($errors.Count) { Fail "[STOP-ALL] $($errors -join ' | ')" }
            } finally { if ($second) { $second.Dispose() }; $first.Dispose() }
        }
        'enqueue-refresh' { $result.data = Add-LibraryRefresh $MediaPath $SubtitlePath $LibraryId }
        'retry-refresh' { $result.data = Invoke-LibraryRefresh }
        'publish-sintel-subtitles' { $result.data = Publish-SintelSubtitles $MediaPath }
        'cancel-confirmation' {
            $event = Get-ModeEvent $Mode
            if (!$event -or $event.state -ne 'WAITING_FOR_USER_CONFIRMATION') { Fail '[CONFIRMATION] 当前没有需要取消的操作。' }
            Save-State (Join-Path $stateRoot "cancel-$Mode.json") @{ operation = $event.operation }
        }
        'store-emby-key' { Save-EmbyKey }
    }
    if ($Action -in 'stop-workbench','stop-all' -and $script:thunderNotice) { $result.message = $script:thunderNotice }
} catch {
    $result.success = $false
    $result.message = Get-SafeError $_
    try { Write-Log 'control' $result.message } catch {}
}
$result | ConvertTo-Json -Depth 14 -Compress
if (!$result.success) { exit 1 }
