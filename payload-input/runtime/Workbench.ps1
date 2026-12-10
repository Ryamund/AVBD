function Get-WorkbenchWsl {
    $registered = Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss\*' |
        Where-Object DistributionName -EQ $settings.wsl
    if (@($registered).Count -ne 1 -or $registered.BasePath.TrimEnd('\') -ne $settings.wslData.TrimEnd('\')) {
        Fail '[WSL] Ubuntu 发行版与项目配置的数据路径不一致。'
    }
}

function Get-WslGateway {
    $route = Invoke-Ubuntu @('ip','-4','route','show','default') 8
    if ($route -notmatch '(?m)^default via ([0-9.]+) dev eth0\b') { Fail '[WSL] 未找到 Ubuntu 的 Windows 专用网关。' }
    $addr = $Matches[1]
    $hostIp = @(Get-NetIPAddress -IPAddress $addr -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object InterfaceAlias -Like 'vEthernet (WSL*')
    if ($hostIp.Count -ne 1) { Fail '[WSL] 默认网关未与 Windows 的 WSL 专用接口匹配。' }
    return $addr
}

function Test-ProjectKeeper([string]$CommandLine) {
    $prefix = '(?i)\s"?-d"?\s+"?' + [regex]::Escape($settings.wsl) + '"?\s+"?-u"?\s+"?root"?\s+"?--exec"?\s+'
    return $CommandLine -match ($prefix + '(?:/usr/bin/env\s+AVBD_KEEPER=[a-f0-9]{32}\s+)?"?(?:(?:/usr)?/bin/)?sleep"?\s+"?infinity"?\s*$')
}

function Get-ProjectKeeperClients($Clients) {
    $record = Read-State (Join-Path $stateRoot 'wsl-keeper.json')
    foreach ($client in $Clients) {
        if ($client.ExecutablePath -ne "$env:windir\System32\wsl.exe" -or !(Test-ProjectKeeper $client.CommandLine)) { continue }
        $created = $client.CreationDate
        if (!$created) { continue }
        $owned = $record -and $record.pid -eq $client.ProcessId -and $record.started -eq $created.ToUniversalTime().Ticks
        if (!$owned) {
            # Older releases logged the launcher PID rather than saving a receipt.
            $log = Join-Path $stateLog ($created.ToString('yyyy-MM-dd') + '.jsonl')
            $expected = "已启动项目专用保活命令，Windows PID $($client.ProcessId)。"
            if (Test-Path -LiteralPath $log) {
                foreach ($line in (Select-String -LiteralPath $log -SimpleMatch $expected -Encoding utf8)) {
                    $event = $line.Line | ConvertFrom-Json
                    if ($event.component -eq 'WSL' -and $event.message -eq $expected -and
                        [math]::Abs(([DateTimeOffset]$event.at - [DateTimeOffset]$created).TotalSeconds) -lt 5) { $owned = $true; break }
                }
            }
        }
        if (!$owned) { continue }
        $client
        $Clients | Where-Object { $_.ParentProcessId -eq $client.ProcessId -and
            $_.ExecutablePath -eq "$env:ProgramFiles\WSL\wsl.exe" -and (Test-ProjectKeeper $_.CommandLine) }
    }
}

function Start-ProjectWsl {
    Get-WorkbenchWsl
    $keeper = @(Get-ProjectKeeperClients @(Get-CimInstance Win32_Process -Filter "Name='wsl.exe'"))
    if (!$keeper) {
        $tag=[guid]::NewGuid().ToString('N')
        $keeperId = Start-OwnedProcess "$env:windir\System32\wsl.exe" @('-d',$settings.wsl,'-u','root','--exec','/usr/bin/env',"AVBD_KEEPER=$tag",'/usr/bin/sleep','infinity')
        $launcher = Get-CimInstance Win32_Process -Filter "ProcessId=$keeperId"
        if (!$launcher -or !(Test-ProjectKeeper $launcher.CommandLine)) { Fail '[WSL] 无法核验保活进程身份。' }
        Save-State (Join-Path $stateRoot 'wsl-keeper.json') @{pid=$keeperId;started=$launcher.CreationDate.ToUniversalTime().Ticks;tag=$tag}
        Write-Log 'WSL' "已启动项目专用保活命令，Windows PID $keeperId。"
    }
    Wait-For 'Ubuntu-24.04' $settings.startupSeconds { Get-WslRunning }
    Save-State (Join-Path $stateRoot 'wsl-shared.json') @{released=$false}
    if ((Invoke-Ubuntu @('cat','/proc/1/comm') 12) -ne 'systemd') { Fail '[WSL] Ubuntu PID 1 不是 systemd。' }
}

function Assert-WslDedicated([bool]$IncludeDocker) {
    Get-WorkbenchWsl
    $wslRegistry = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss'
    $defaultId = (Get-ItemProperty -LiteralPath $wslRegistry).DefaultDistribution
    $defaultIsProject = $defaultId -and (Get-ItemProperty -LiteralPath (Join-Path $wslRegistry $defaultId)).DistributionName -eq $settings.wsl
    $clients = @(Get-CimInstance Win32_Process -Filter "Name='wsl.exe'")
    $ownedIds = @(Get-ProjectKeeperClients $clients | ForEach-Object ProcessId)
    $foreignClient = @($clients | Where-Object {
        $line = $_.CommandLine
        $target = '(?i)\s"?(?:-d|--distribution)"?\s+"?' + [regex]::Escape($settings.wsl) + '"?(?=\s|$)'
        if ($line -match '\s"?(?:-d|--distribution)"?\s+') {
            $line -match $target -and $_.ProcessId -notin $ownedIds
        } elseif ($defaultIsProject) {
            $parameters = [regex]::Match($line,'^(?:"[^"]+"|\S+)\s*(.*)$').Groups[1].Value
            !$parameters -or $parameters -match '^(?:(?:-e|-u|--exec|--user|--cd)\s|[^-])'
        }
    })
    if ($foreignClient.Count) { Fail "[SHARED] Ubuntu 有外部客户端（Windows PID $($foreignClient.ProcessId -join ', ')）。" }
    $probe = [IO.File]::ReadAllText((Join-Path $script:runtimeRoot 'wsl_sessions.py'))
    $sessions = Invoke-Ubuntu @('python3','-I','-B','-c',$probe) 10 | ConvertFrom-Json
    if (!$sessions.checked) { Fail '[WSL] 无法核实 Ubuntu 登录会话，已保留发行版。' }
    if ($sessions.external.Count) { Fail "[SHARED] Ubuntu 保留外部会话 $($sessions.external -join ', ')。" }
    if ($IncludeDocker) {
        $containers = @(Get-RunningContainers)
        if (@($containers | Where-Object { $_ -ne $settings.avdbContainer }).Count) {
            Fail '[SHARED] 项目发行版内有其他运行中的容器，保留 Ubuntu 和 Docker。'
        }
    }
    if (@(Get-ContainerdJobs).Count) { Fail '[SHARED] containerd 还有其他命名空间任务，保留 Ubuntu 和 Docker。' }
}

function Release-SharedWorkbench([string]$Reason) {
    if((Get-WslRunning) -and (Get-DockerState) -eq 'active' -and (Get-AvdbContainer).running){Fail '[AVDB] 项目容器尚未退出。'}
    $keepers=@(Get-ProjectKeeperClients @(Get-CimInstance Win32_Process -Filter "Name='wsl.exe'"))
    if($keepers.Count){
        $receipt=Read-State (Join-Path $stateRoot 'wsl-keeper.json')
        if($receipt.tag -notmatch '^[a-f0-9]{32}$'){Fail '[WSL] 旧版保活进程缺少释放凭据，请在外部会话结束后重试。'}
        $release=@'
import os,signal,sys
from pathlib import Path
tag=b'AVBD_KEEPER='+sys.argv[1].encode()
matches=[]
for p in Path('/proc').glob('[0-9]*'):
    try:
        if (p/'exe').readlink()==Path('/usr/bin/sleep') and (p/'cmdline').read_bytes()==b'/usr/bin/sleep\0infinity\0' and tag in (p/'environ').read_bytes().split(b'\0'):
            matches.append(int(p.name))
    except (FileNotFoundError,ProcessLookupError,PermissionError):pass
if len(matches)!=1:sys.exit(4)
os.kill(matches[0],signal.SIGTERM)
'@
        [void](Invoke-Ubuntu @('python3','-I','-B','-c',$release,$receipt.tag) 8)
        Wait-For '项目保活进程退出' 10 { !@(Get-ProjectKeeperClients @(Get-CimInstance Win32_Process -Filter "Name='wsl.exe'")).Count }
    }
    Save-State (Join-Path $stateRoot 'wsl-shared.json') @{released=$true;reason=$Reason}
    Write-Log 'WSL' "项目工作负载已退出。$Reason"
}

function Get-DockerState { Invoke-Ubuntu @('systemctl','is-active','docker.service') 8 @(0,3,4) }

function Get-RunningContainers {
    $result = Invoke-Ubuntu @('docker','ps','--format','{{.Names}}') 8
    if ($result) { $result -split '\r?\n' | Where-Object { $_ } }
}

function Get-ContainerdJobs {
    $result = Invoke-Ubuntu @('sh','-c','set -e; if systemctl is-active --quiet containerd; then namespaces=$(ctr namespaces list -q); for ns in $namespaces; do ctr -n "$ns" tasks list -q; done; fi') 8
    if ($result) { $result -split '\r?\n' | Where-Object { $_ } }
}

function Get-AvdbContainer {
    $line = Invoke-Ubuntu @('docker','ps','-a','--no-trunc','--filter',("name=^/" + $settings.avdbContainer + '$'),'--format','{{.ID}}') 8
    if (!$line) { return @{ present = $false; running = $false; healthy = $false } }
    if ($line -notmatch '^[a-f0-9]{64}$') { Fail '[AVDB] 容器 ID 无法唯一确认。' }
    $format = '{{.Name}}|{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}|{{index .Config.Labels "com.docker.compose.project"}}|{{index .Config.Labels "com.docker.compose.service"}}|{{index .Config.Labels "com.docker.compose.project.config_files"}}|{{range .Mounts}}{{if eq .Destination "/data"}}{{.Source}}:{{.Type}}{{end}}{{end}}'
    $current = (Invoke-Ubuntu @('docker','inspect','--type','container','--format',$format,$line) 8) -split '\|'
    if ($current.Count -ne 7 -or $current[0] -cne ('/' + $settings.avdbContainer) -or 
        $current[3] -cne 'avbd' -or $current[4] -cne 'avdb' -or $current[5] -cne $settings.compose -or
        $current[6] -cne ($settings.avdbDataMount + ':bind')) {
        Fail '[AVDB] 同名容器的 Compose 归属或数据挂载不匹配，保留该容器。'
    }
    return @{ id=$line; present=$true; running=($current[1] -in @('running','paused','restarting')); healthy=($current[1] -eq 'running' -and $current[2] -eq 'healthy') }
}

function Invoke-Compose([string[]]$ArgsList, [int]$Seconds) {
    Invoke-Ubuntu (@('docker','compose','--project-name','avbd','-f',$settings.compose) + $ArgsList) $Seconds
}

function Get-Amane($Path, [string]$Method = 'GET', $Body) {
    $token = [IO.File]::ReadAllText((Join-Path $settings.amaneData 'token')).Trim()
    $r = Request-Local $settings.amaneUrl "/api/$Path" $Method @{ Authorization = "Bearer $token" } $Body
    Assert-Http $r @(200,201,202,204) 'AMANE' $Path
    if ($r.Content) { return $r.Content | ConvertFrom-Json }
}

function Assert-AmaneInstance {
    $itsConfig = Get-Amane 'system/desktop'
    if ($itsConfig.data_dir -ne $settings.amaneData) { Fail '[AMANE] API 对应的数据目录不是项目实例。' }
    return $itsConfig
}

function Start-Amane {
    $owners = Get-DesktopOwners
    if (!$owners.amane.Count) {
        if ($owners.amaneDesktop.Count -or @(Get-Listener 18000).Count) { Fail '[AMANE] 桌面进程或端口已被占用。' }
        $amaneEnv = @{ AMANE_HOST = '127.0.0.1'; AMANE_PORT = '18000'; AMANE_DATA_DIR = $settings.amaneData;
            AMANE_LOG_DIR = $settings.amaneLogs; AMANE_SAFE_DIRS = 'D:\MediaLibrary'; AMANE_SUPERVISED = '1' }
        $ownerId = Start-OwnedProcess $settings.amaneExe @() $amaneEnv
        Write-Log 'Amane' "已启动受控进程 PID $ownerId。"
    }
    Wait-For 'Amane API' $settings.startupSeconds {
        try { [void](Assert-AmaneInstance); return $true } catch { return $false }
    }
    $restore = Read-State (Join-Path $stateRoot 'amane-resume.json')
    if ($restore -and $restore.resume) {
        [void](Get-Amane 'tasks/worker/resume' 'POST')
        Save-State (Join-Path $stateRoot 'amane-resume.json') @{ resume=$false }
    }
}

function Stop-Amane {
    $owners = Get-DesktopOwners
    if (!$owners.amane.Count -and !$owners.amaneDesktop.Count) { return }
    if ($owners.amane.Count -ne 1 -or $owners.amaneDesktop.Count) {
        Fail '[AMANE] 检测到桌面程序管理的实例。请从 Amane 托盘正常退出后重试。'
    }
    $ownerId = [int]$owners.amane[0].ProcessId
    $mode = Assert-AmaneInstance
    if (!(Get-Amane 'tasks/worker').paused) {
        Save-State (Join-Path $stateRoot 'amane-resume.json') @{ resume=$true }
        [void](Get-Amane 'tasks/worker/pause' 'POST')
    }
    Wait-For 'Amane 正在处理的任务' 30 {
        $active = Get-Amane 'tasks'
        return !@($active.items | Where-Object { $_.status -notin @('done','failed','cancelled','canceled','skipped','pending','queued','waiting') }).Count
    }
    if ($mode.supervised) {
        try { [void](Get-Amane 'system/restart' 'POST') }
        catch {
            if (Get-Process -Id $ownerId -ErrorAction SilentlyContinue) { throw }
        }
    } else {
        # Existing unmanaged Uvicorn process: use its dedicated console's normal SIGINT path.
        $signalScript = Join-Path $script:runtimeRoot 'Send-AmaneInterrupt.ps1'
        try { [void](Invoke-Native (Get-Process -Id $PID).Path @('-NoProfile','-File',$signalScript,[string]$ownerId,$settings.amaneExe) 12) }
        catch { Fail '[AMANE] 旧实例拒绝受控退出，且无可安全使用的专属控制台。请在原 Amane 会话正常退出。' }
    }
    Wait-For 'Amane 进程与 API 监听' $settings.exitSeconds {
        return !(Get-Process -Id $ownerId -ErrorAction SilentlyContinue) -and !@(Get-Listener 18000 $ownerId).Count
    }
    Write-Log 'Amane' "正常退出并核对监听，PID $ownerId。"
}

function Start-Workbench {
    Start-ProjectWsl
    $ip = Get-WslGateway
    [void](Invoke-Ubuntu @('systemctl','start','docker.service') 30)
    Wait-For 'Docker Engine' $settings.startupSeconds { (Get-DockerState) -eq 'active' }
    try { [void](Invoke-Compose @('config','--quiet') 15) }
    catch { Fail '[AVDB] Docker Compose 配置检查失败。' }
    $container = Get-AvdbContainer
    Start-Thunder $ip (!$container.running)
    if (!$container.running) {
        try { [void](Invoke-Compose @('up','-d','--pull','never','--no-build','avdb') 35) }
        catch { Fail '[AVDB] 容器启动失败，请检查项目日志和 Compose。' }
    }
    Wait-For 'AVdb 容器及 HTTP' $settings.startupSeconds {
        return (Get-AvdbContainer).healthy -and (Probe-Http $settings.avdbUrl '/') -eq 200
    }
    Start-Amane
    Start-LibraryWorker
}

function Get-LibraryWorker {
    $entry = Read-State (Join-Path $stateRoot 'library-worker.json')
    if (!$entry) { return $null }
    $proc = Get-Process -Id $entry.pid -ErrorAction SilentlyContinue
    if ($proc -and $proc.ProcessName -eq 'pwsh' -and $proc.StartTime.ToUniversalTime().Ticks -eq $entry.started) {
        return $entry
    }
    return $null
}

function Start-LibraryWorker {
    $worker=Get-LibraryWorker
    if ($worker) {
        if (Test-CurrentLibraryWorker $worker) {return}
        Fail '[INTAKE] 正在运行的入库监控与控制中心版本不一致或无法核实。请正常关闭 A 后重新开启。'
    }
    $scriptPath = Join-Path $script:runtimeRoot 'Watch-Library.ps1'
    $procId = Start-OwnedProcess (Get-Process -Id $PID).Path @('-NoProfile','-NonInteractive','-File',$scriptPath)
    Wait-For '本地入库监控' 10 { return Test-CurrentLibraryWorker (Get-LibraryWorker) }
    Write-Log 'Library' "入库监控已运行，PID $procId。"
}

function Test-CurrentLibraryWorker($Worker) {
    if (!$Worker -or $Worker.runtime -ne $script:runtimeRoot -or $Worker.settingsHash -ne $loadedSettingsHash) {return $false}
    $proc=Get-CimInstance Win32_Process -Filter "ProcessId=$([int]$Worker.pid)"
    if ($proc.Name -ne 'pwsh.exe' -or $proc.CommandLine -notmatch '(?i)\s-File\s+(?:"([^"]+)"|(\S+))') {return $false}
    $actual=if ($Matches[1]) {$Matches[1]} else {$Matches[2]}
    return $actual -eq (Join-Path $script:runtimeRoot 'Watch-Library.ps1')
}

function Stop-LibraryWorker {
    $worker = Get-LibraryWorker
    if (!$worker) { return }
    Save-State (Join-Path $stateRoot 'library-worker-stop.json') @{ instance=$worker.instance }
    Wait-For '本地入库监控' 70 { return $null -eq (Get-LibraryWorker) }
    Write-Log 'Library' '入库监控已退出。'
}

function Stop-Avdb {
    if (!(Get-WslRunning)) { return }
    Get-WorkbenchWsl
    if ((Get-DockerState) -ne 'active') { return }
    $container=Get-AvdbContainer
    if ($container.running) {
        [void](Invoke-Ubuntu @('docker','stop','--time','-1',$container.id) 35)
        Wait-For 'AVdb 容器' 12 { !(Get-AvdbContainer).running }
    }
}

function Stop-WorkbenchInfrastructure {
    if (!(Get-WslRunning)) { return }
    Get-WorkbenchWsl
    $docker=(Get-DockerState) -eq 'active'
    if ($docker -and (Get-AvdbContainer).running) { Fail '[WSL] AVdb 仍在运行。' }
    $shared=Read-State (Join-Path $stateRoot 'wsl-shared.json')
    if ($shared.released -and !@(Get-ProjectKeeperClients @(Get-CimInstance Win32_Process -Filter "Name='wsl.exe'")).Count) { return }
    try {
        Assert-WslDedicated $docker
        [void](Invoke-Ubuntu @('systemctl','stop','docker.socket','docker.service','containerd.service') 30)
        Wait-For 'Docker Engine' 15 { (Get-DockerState) -in @('inactive','failed','unknown') }
        Assert-WslDedicated $false
        $keepers = @(Get-ProjectKeeperClients @(Get-CimInstance Win32_Process -Filter "Name='wsl.exe'"))
        [void](Invoke-Native "$env:windir\System32\wsl.exe" @('--terminate',$settings.wsl) 20)
        Wait-For 'Ubuntu 发行版' 15 { return !(Get-WslRunning) }
        Wait-For 'Windows 项目保活进程' 10 {
            foreach ($keeper in $keepers) {
                $live = Get-CimInstance Win32_Process -Filter "ProcessId=$($keeper.ProcessId)"
                if ($live -and $live.CreationDate -eq $keeper.CreationDate) { return $false }
            }
            return $true
        }
        Write-Log 'WSL' '专属 Ubuntu 发行版实际停止。'
    } catch {
        $reason=Get-SafeError $_
        if (!$reason.StartsWith('[SHARED]')) { throw }
        Release-SharedWorkbench $reason
    }
}

function Stop-WorkbenchStep([string]$Component) {
    switch ($Component) {
        'AVdb' { Stop-Avdb }
        '入库监控' { Stop-LibraryWorker }
        'Amane' { Stop-Amane }
        '迅雷桥接' { Stop-Thunder }
        'WSL/Docker' { Stop-WorkbenchInfrastructure }
        default { Fail '[WORKBENCH] 未识别的关停组件。' }
    }
}

function Stop-Workbench([scriptblock]$BeforeDownloader) {
    $failures=$script:stopFailures
    foreach ($component in @('AVdb','入库监控','Amane','迅雷桥接','WSL/Docker')) {
        if ($component -eq '迅雷桥接' -and $BeforeDownloader) { & $BeforeDownloader }
        if ($component -eq 'WSL/Docker' -and ($failures.Contains('AVdb'))) { continue }
        try { Stop-WorkbenchStep $component }
        catch {
            $failures[$component]=Get-SafeError $_
            Write-Log $component $failures[$component]
        }
    }
    if ($failures.Count) { Fail (Format-StopFailures $failures) }
    $shared=(Read-State (Join-Path $stateRoot 'wsl-shared.json')).released
    $owners = Get-DesktopOwners
    if ($owners.amane.Count -or $owners.amaneDesktop.Count -or (!$shared -and (Get-WslRunning)) -or (Get-LibraryWorker) -or (Get-ThunderStatus).running) {
        Fail '[WORKBENCH] 服务仍有残留，控制中心保留。'
    }
}
