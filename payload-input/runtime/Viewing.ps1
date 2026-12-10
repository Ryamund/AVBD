function Get-EmbyIdentity {
    try {
        $response = Request-Local $settings.embyUrl '/emby/System/Info/Public'
        if ($response.StatusCode -eq 200) { return ($response.Content | ConvertFrom-Json).Id }
    } catch {}
    return $null
}

function Get-EmbyService($Owners) {
    $ancestors = [Collections.Generic.HashSet[int]]::new()
    foreach ($owner in $Owners) {
        $parentId = [int]$owner.ParentProcessId
        for ($i = 0; $parentId -gt 0 -and $i -lt 4; $i++) {
            if (!$ancestors.Add($parentId)) { break }
            $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$parentId" -ErrorAction SilentlyContinue
            if (!$parent -or $parent.Name -match '^(explorer|pwsh|powershell)\.exe$') { break }
            $parentId = [int]$parent.ParentProcessId
        }
    }
    $exe = [regex]::Escape($settings.embyExe)
    $root = [regex]::Escape($settings.embyData)
    $services = @(Get-CimInstance Win32_Service | Where-Object {
        ($_.PathName -match ('^(?i)"?' + $exe + '"?(?=\s|$)') -and
            $_.PathName -match ('(?i)\s-programdata\s+"?' + $root + '"?(?=\s|$)')) -or
        ($_.ProcessId -gt 0 -and ($_.ProcessId -in $Owners.ProcessId -or $ancestors.Contains([int]$_.ProcessId)) -and $_.Name -match 'Emby')
    })
    if ($services.Count -gt 1) { Fail '[EMBY] 多个 Windows 服务指向该实例，需先核对注册信息。' }
    return $services | Select-Object -First 1
}

function Get-EmbyHeaders {
    if ([IO.File]::Exists($embyKey)) { return @{ 'X-Emby-Token' = (Get-Secret $embyKey) } }
    return @{}
}

function Request-Emby([string]$Path, [string]$Method = 'GET', $Body) {
    if ($settings.embyUrl -notmatch '^http://127[.]0[.]0[.]1:\d+$') { Fail '[EMBY] 服务控制只允许回环地址。' }
    return Request-Local $settings.embyUrl "/emby$Path" $Method (Get-EmbyHeaders) $Body
}

function Save-EmbyKey {
    if ((Get-EmbyIdentity) -ne $settings.embyServerId) { Fail '[EMBY] 请先启动并核对原 Emby 实例。' }
    $secure = Read-Host '输入已经在 Emby 管理页面生成的专用 API 密钥' -AsSecureString
    $buffer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    $plain = $null
    $temp = $embyKey + '.' + [Guid]::NewGuid().ToString('N') + '.tmp'
    try {
        $key = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($buffer)
        $r = Request-Local $settings.embyUrl '/emby/System/Info' 'GET' @{ 'X-Emby-Token'=$key }
        Assert-Http $r @(200) 'EMBY' '验证专用密钥'
        Add-Type -AssemblyName System.Security.Cryptography.ProtectedData
        $plain = [Text.Encoding]::UTF8.GetBytes($key)
        $protected = [Security.Cryptography.ProtectedData]::Protect($plain,$null,'CurrentUser')
        [IO.File]::WriteAllBytes($temp,$protected)
        [IO.File]::Move($temp,$embyKey,$true)
        Write-Log 'Emby' '专用 API 密钥通过本机验证，已用当前账户 DPAPI 加密保存。'
    } finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($buffer)
        if ($plain) { [Array]::Clear($plain) }
        $secure.Dispose()
        if ([IO.File]::Exists($temp)) { [IO.File]::Delete($temp) }
    }
}

function Start-Viewing {
    $owners = (Get-DesktopOwners).emby
    if ($owners.Count -gt 1) { Fail '[EMBY] 项目 Emby 实例不唯一。' }
    $service = Get-EmbyService $owners
    if (!$owners.Count) {
        if (@(Get-Listener 8096).Count -and (!$service -or $service.State -eq 'Stopped')) { Fail '[EMBY] 8096 已被其他实例占用。' }
        if ($service) {
            if ($service.State -eq 'Stopped') { Start-Service -Name $service.Name }
            Write-Log 'Emby' "Windows 服务模式 $($service.Name)。"
        } else {
            $procId = Start-OwnedProcess $settings.embyExe @('-programdata',$settings.embyData)
            Write-Log 'Emby' "原桌面实例启动 PID $procId。"
        }
    }
    Wait-For 'Emby 已登记实例 API' $settings.startupSeconds {
        $p = (Get-DesktopOwners).emby
        return $p.Count -eq 1 -and @(Get-Listener 8096 $p[0].ProcessId).Count -gt 0 -and (Get-EmbyIdentity) -eq $settings.embyServerId
    }
    Set-ModeEvent 'B' 'RUNNING' 'Emby 已可播放，正在检查待刷新记录。'
    try { [void](Invoke-LibraryRefresh) }
    catch { Write-Log 'Emby' "播放 API 正常，待刷新保留。$(Get-SafeError $_)" }
}

function Wait-EmbyConfirmation([int]$OwnerId, [string]$Reason) {
    $seconds = $settings.confirmationSeconds
    Set-ModeEvent 'B' 'WAITING_FOR_USER_CONFIRMATION' "$Reason 请在 Emby 控制台正常关机并确认，或选择取消。等待 $seconds 秒。"
    $deadline = [DateTimeOffset]::UtcNow.AddSeconds($seconds)
    do {
        if (!(Get-Process -Id $OwnerId -ErrorAction SilentlyContinue)) { return }
        $cancel = Read-State (Join-Path $stateRoot 'cancel-B.json')
        if ($cancel -and $cancel.operation -eq $script:operation) { Fail '[EMBY] 用户取消了关机确认。' }
        Start-Sleep -Milliseconds 500
    } while ([DateTimeOffset]::UtcNow -lt $deadline)
    Fail "[EMBY] 等待关机确认超过 $seconds 秒，目标进程仍在运行。"
}

function Stop-Viewing {
    $owners = (Get-DesktopOwners).emby
    if ($owners.Count -gt 1) { Fail '[EMBY] 项目 Emby 实例不唯一，关机已取消。' }
    $service = Get-EmbyService $owners
    if (!$owners.Count -and (!$service -or $service.State -eq 'Stopped')) { return }
    $ownerId = if ($owners.Count) { [int]$owners[0].ProcessId } else { 0 }
    if ($service) {
        if ($service.State -notin @('Stopped','Stop Pending')) {
            [void](Invoke-Native "$env:windir\System32\sc.exe" @('stop',$service.Name) 12)
        }
        Write-Log 'Emby' "已请求 Windows 服务 $($service.Name) 正常停止。"
    } else {
        $identity = Get-EmbyIdentity
        if ($identity -and $identity -ne $settings.embyServerId) { Fail '[EMBY] API 对应另一实例，关机已取消。' }
        if (!$identity -or !@(Get-Listener 8096 $ownerId).Count) {
            Wait-EmbyConfirmation $ownerId 'Emby 本机 API 暂不可用。'
        } else {
            $reply = $null
            try { $reply = Request-Emby '/System/Shutdown' 'POST' }
            catch {
                # The server can close the connection after accepting shutdown.
                Wait-For 'Emby 关机请求后端口变化' 8 {
                    return !(Get-Process -Id $ownerId -ErrorAction SilentlyContinue) -or !@(Get-Listener 8096 $ownerId).Count
                }
            }
            if ($reply -and $reply.StatusCode -notin @(200,204)) {
                Wait-EmbyConfirmation $ownerId "Emby 关机 API 返回 HTTP $($reply.StatusCode)。"
            }
            if ($reply -and $reply.StatusCode -in @(200,204)) { Write-Log 'Emby' "正常关机 API HTTP $($reply.StatusCode)。" }
        }
    }
    Set-ModeEvent 'B' 'STOPPING' '正在核验 Emby 进程、托盘和端口退出。'
    Wait-For 'Emby 进程与 8096 监听' $settings.exitSeconds {
        $running = (Get-DesktopOwners).emby
        $tray = @(Get-ExactProcess (Join-Path (Split-Path -Parent $settings.embyExe) 'embytray.exe') |
            Where-Object { $ownerId -gt 0 -and $_.ParentProcessId -eq $ownerId })
        $scmStopped = !$service -or (Get-Service -Name $service.Name).Status -eq 'Stopped'
        return !$running.Count -and !$tray.Count -and (!$ownerId -or !@(Get-Listener 8096 $ownerId).Count) -and $scmStopped
    }
}

function Get-ProjectStatus {
    $p = Get-DesktopOwners
    $events = @{ A = (Get-ModeEvent 'A'); B = (Get-ModeEvent 'B') }
    # Serialize the check-and-use of WSL with mode changes. An Ubuntu query can boot a stopped distro.
    $lease = Open-WorkbenchReadLock
    try {
        $wsl = Get-WslRunning
        $docker = if (!$wsl) { 'inactive' } elseif (!$lease) { 'changing' } else { Get-DockerState }
        $avdb = if ($docker -eq 'active') { Get-AvdbContainer } else { @{ present=$false; running=$false; healthy=$false } }
    } finally { if ($lease) { $lease.Dispose() } }
    $avdbHttp = if ($avdb.running) { Probe-Http $settings.avdbUrl '/' } else { 0 }
    $amane = $null
    if ($p.amane.Count -eq 1) {
        try { $amane = Assert-AmaneInstance } catch {}
    }
    $amaneWorker = if ($amane) { try { (Get-Amane 'tasks/worker').paused } catch { $null } } else { $null }
    $emby = $p.emby.Count -eq 1 -and (Get-EmbyIdentity) -eq $settings.embyServerId
    $service = Get-EmbyService $p.emby
    $refresh = Read-State $stateFile
    $worker = Get-LibraryWorker
    $currentWorker=Test-CurrentLibraryWorker $worker
    $thunder = Get-ThunderStatus
    $shared=$wsl -and $lease -and !$avdb.running -and (Read-State (Join-Path $stateRoot 'wsl-shared.json')).released
    $aOff = (!$wsl -or $shared) -and !$p.amane.Count -and !$p.amaneDesktop.Count -and !$worker -and !$thunder.running -and
        !@(Get-ProjectKeeperClients @(Get-CimInstance Win32_Process -Filter "Name='wsl.exe'")).Count
    $aOn = $wsl -and $docker -eq 'active' -and $avdb.healthy -and $avdbHttp -eq 200 -and
        $thunder.running -and $thunder.online -and $null -ne $amaneWorker -and $currentWorker
    $bOff = !$p.emby.Count -and (!$service -or $service.State -eq 'Stopped')
    $holdText=''
    if ($avdb.running) {
        try {
            $response=Request-Local $settings.avdbUrl '/avbd/access-status'
            if ($response.StatusCode -ne 200){throw 'access-status'}
            $access=$response.Content | ConvertFrom-Json
            $holdText=$access.message
            if($access.limited){$holdText+=' 打开 AVdb → 检查并恢复访问。'}
        } catch {$holdText='暂时无法读取本机 AVdb 访问状态。'}
    }
    $modes = [ordered]@{}
    foreach ($name in @('A','B')) {
        $off = if ($name -eq 'A') { $aOff } else { $bOff }
        $on = if ($name -eq 'A') { $aOn } else { $emby }
        $event = $events[$name]
        $state = if ($event.state -in @('STARTING','STOPPING','WAITING_FOR_USER_CONFIRMATION')) { $event.state }
            elseif ($event.state -eq 'STOP_FAILED' -and !$off) { 'STOP_FAILED' }
            elseif ($on) { 'RUNNING' } elseif ($off) { 'OFF' } else { 'START_FAILED' }
        $message = if ($name -eq 'A' -and $shared -and $off) {'项目进程已退出；共享 Ubuntu 供其他工作使用。'}
            elseif ($name -eq 'A' -and $worker -and !$currentWorker) {'入库监控与控制中心的运行版本不一致或无法核实。请正常关闭 A 后重新开启。'}
            elseif ($name -eq 'A' -and $thunder.running -and !$thunder.online) {'迅雷桥接已启动，等待迅雷微应用连接。'}
            elseif ($event -and $event.state -eq $state) { $event.message }
            elseif ($state -eq 'RUNNING') { '真实状态验证通过。' }
            elseif ($state -eq 'OFF') { '项目服务已关闭。' }
            else { '部分服务未达到运行条件，请查看组件状态。' }
        $modes[$name] = @{ state=$state; message=$message; actualOff=[bool]$off; healthy=[bool]$on }
        if ($state -eq 'STOP_FAILED' -and $event.failedComponents) {
            $modes[$name].failedComponents=@($event.failedComponents.Keys)
        }
    }
    return [ordered]@{
        modes=$modes
        services=[ordered]@{
            Ubuntu=@{ running=[bool]$wsl }; Docker=@{ state=$docker }
            AVdb=@{ running=$avdb.running; healthy=$avdb.healthy; http=$avdbHttp; accessNotice=$holdText }
            Amane=@{ pids=@($p.amane | ForEach-Object ProcessId); ready=$null -ne $amane; workerPaused=$amaneWorker; supervised=$amane.supervised }
            LibraryWorker=@{ ready=$currentWorker; pid=$worker.pid }
            Thunder=@{ready=[bool]$thunder.online; running=[bool]$thunder.running; active=@($thunder.tasks | Where-Object state -NotIn @('COMPLETED','FAILED','CANCELLED')).Count}
            Emby=@{ pids=@($p.emby | ForEach-Object ProcessId); ready=$emby; mode=$(if ($service) {'Windows 服务'} else {'桌面进程'}) }
        }
        refresh=@{ pending=[bool]$refresh.library_refresh_pending; count=@($refresh.entries | Where-Object {$_}).Count; error=$refresh.error }
    }
}

function Get-ProjectResources {
    $p = Get-DesktopOwners
    $owned = @($p.amane + $p.amaneDesktop + $p.emby)
    $watch = Get-LibraryWorker
    if ($watch) { $owned += Get-CimInstance Win32_Process -Filter "ProcessId=$($watch.pid)" }
    $owned += @(Get-ExactProcess (Join-Path (Split-Path -Parent $settings.embyExe) 'embytray.exe') |
        Where-Object ParentProcessId -In $p.emby.ProcessId)
    $metrics = foreach ($item in $owned) {
        $process = Get-Process -Id $item.ProcessId -ErrorAction SilentlyContinue
        if (!$process) { continue }
        [ordered]@{ name=$item.Name; pid=$item.ProcessId; cpuSeconds=[Math]::Round($process.CPU,3);
            workingSet=$process.WorkingSet64; privateBytes=$process.PrivateMemorySize64;
            ioReadBytes=[int64]$item.ReadTransferCount; ioWriteBytes=[int64]$item.WriteTransferCount;
            tcpConnections=@(Get-NetTCPConnection -OwningProcess $item.ProcessId -State Established -ErrorAction SilentlyContinue).Count }
    }
    $wsl = Get-WslRunning
    $disks = @(Get-PSDrive C,D -PSProvider FileSystem | ForEach-Object { @{ drive=$_.Name; free=$_.Free } })
    $vm = @(Get-Process VmmemWSL,Vmmem -ErrorAction SilentlyContinue |
        ForEach-Object { @{ name=$_.ProcessName; pid=$_.Id; workingSet=$_.WorkingSet64; cpuSeconds=[Math]::Round($_.CPU,3) } })
    $diskRate = @(Get-CimInstance Win32_PerfFormattedData_PerfDisk_LogicalDisk -ErrorAction SilentlyContinue |
        Where-Object Name -In @('C:','D:') |
        ForEach-Object { @{ drive=$_.Name; readBytesPerSec=$_.DiskReadBytesPersec; writeBytesPerSec=$_.DiskWriteBytesPersec } })
    $lease = Open-WorkbenchReadLock
    try { $wslNetwork = if ($lease -and $wsl -and (Get-WslRunning)) {
        $traffic = Invoke-Ubuntu @('cat','/sys/class/net/eth0/statistics/rx_bytes','/sys/class/net/eth0/statistics/tx_bytes') 8
        $values = $traffic -split '\s+'
        if ($values.Count -eq 2 -and $values[0] -match '^\d+$' -and $values[1] -match '^\d+$') {
            @{ rxBytes=[int64]$values[0]; txBytes=[int64]$values[1] }
        }
    } } finally { if ($lease) { $lease.Dispose() } }
    return @{ utc=[DateTimeOffset]::UtcNow.ToString('o'); project=@($metrics); projectWsl=[bool]$wsl;
        hypervisor=$vm; disks=$disks; hostDiskRate=$diskRate; wslNetwork=$wslNetwork }
}
