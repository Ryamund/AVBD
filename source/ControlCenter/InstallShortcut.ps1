#Requires -Version 7.4
param([Parameter(Mandatory)][string]$Program,[switch]$VerifyOnly,[switch]$RequireRunning)
$ErrorActionPreference = 'Stop'
$releaseRoot = [IO.Path]::GetFullPath('D:\Applications\AVBD-ControlCenter\releases')
$binary = Get-Item -LiteralPath $Program
if ($binary.PSIsContainer -or $binary.Name -ne 'AVBD.ControlCenter.exe' -or $binary.Directory.Parent.FullName -ne $releaseRoot) {
    throw 'The shortcut target must be a direct release in the AVBD release store.'
}
if ($RequireRunning -and !$VerifyOnly) {throw 'RequireRunning 仅用于 VerifyOnly。'}
$desktop = [Environment]::GetFolderPath('DesktopDirectory')
$linkPath = Join-Path $desktop 'AVBD 影视控制中心.lnk'
$trace = Join-Path (Split-Path -Parent $PSScriptRoot) 'tools/ReleaseTrace.ps1'
$hostExe = (Get-Process -Id $PID).Path
$verified = $null
if (!$VerifyOnly) {
    # Verify before creating or writing any shortcut or state lock.
    $check = & $hostExe -NoProfile -NonInteractive -File $trace -Mode Verify -ReleaseRoot $binary.DirectoryName -ReleaseStore $releaseRoot -RequirePublished
    if ($LASTEXITCODE -ne 0) {throw "发布身份或回滚核验失败。$check"}
    $verified = $check | ConvertFrom-Json
    if ($verified.result -ne 'PASS' -or $verified.buildId -ne $binary.Directory.Name) {
        throw '发布身份与目录不符。'
    }
}

function Assert-ShortcutProperties($Shortcut) {
    if ($Shortcut.TargetPath -ne $binary.FullName -or $Shortcut.Arguments -ne '' -or
        $Shortcut.WorkingDirectory -ne $binary.DirectoryName -or
        $Shortcut.IconLocation -ne "$($binary.FullName),0") {
        throw 'Shortcut verification failed.'
    }
}

$shell = New-Object -ComObject WScript.Shell
$locks = @()
$mutex = $null
$ownsMutex = $false
try {
    if (!$VerifyOnly) {
        $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
        $mutex = [Threading.Mutex]::new($false, ('Local\AVBD.ControlCenter.' + $sid))
        try {$ownsMutex = $mutex.WaitOne(0)} catch [Threading.AbandonedMutexException] {$ownsMutex = $true}
        if (!$ownsMutex) {throw '控制中心正在运行；退出后才能切换入口。'}
    }
    $existing = Test-Path -LiteralPath $linkPath -PathType Leaf
    $originalHash = $null
    $originalTarget = $null
    if ($existing) {
        $originalFile = Get-Item -LiteralPath $linkPath -Force
        if ($originalFile.Attributes -band [IO.FileAttributes]::ReparsePoint) {throw '快捷方式为重解析点。'}
        $originalHash = (Get-FileHash -LiteralPath $linkPath).Hash
        $originalTarget = $shell.CreateShortcut($linkPath).TargetPath
    }

    $runtime = Join-Path $binary.DirectoryName 'runtime'
    $settingsPath = Join-Path $runtime 'settings.json'
    $settings = Get-Content -LiteralPath $settingsPath -Raw | ConvertFrom-Json
    if (!$VerifyOnly) {
        $previous = Join-Path $releaseRoot "$($verified.previousReleaseId)/AVBD.ControlCenter.exe"
        if ($existing -and $originalTarget -notin @($previous, $binary.FullName)) {
            throw '当前入口与发布包记录的上一稳定版本不符。'
        }
        $previousSettings = Get-Content -LiteralPath (Join-Path (Split-Path -Parent $previous) 'runtime/settings.json') -Raw | ConvertFrom-Json
        try {
            foreach ($state in (@($settings.state, $previousSettings.state) | Sort-Object -Unique)) {
                if (!$state -or ![IO.Path]::IsPathFullyQualified($state)) {throw '无效状态目录。'}
                foreach ($mode in 'mode-A.lock','mode-B.lock') {
                    $locks += [IO.File]::Open((Join-Path $state $mode),'OpenOrCreate','ReadWrite','None')
                }
            }
        } catch {throw "后台仍在使用发布状态，或无法锁定状态目录。$($_.Exception.Message)"}
    }
    $monitor = Join-Path $runtime 'Watch-Library.ps1'
    $instances = @(Get-CimInstance Win32_Process -Filter "Name='AVBD.ControlCenter.exe'")
    if ($instances.Count -and (!$VerifyOnly -or @($instances | Where-Object ExecutablePath -ne $binary.FullName).Count)) {
        throw '控制中心仍在运行，或运行路径无法确认。'
    }
    $currentWorkers = @()
    $processes = @(Get-CimInstance Win32_Process -Filter "Name='pwsh.exe' OR Name='python.exe' OR Name='pythonw.exe'")
    foreach ($proc in $processes) {
        $command = $proc.CommandLine
        if (!$command -or $command.IndexOf($releaseRoot + '\',[StringComparison]::OrdinalIgnoreCase) -lt 0) {continue}
        if ($command -notmatch '(?i)(?:Watch-Library\.ps1|runtime[\\/]thunder[\\/]bridge\.py)(?=["\s]|$)') {continue}
        if (!$VerifyOnly) {throw '仍有 AVBD 入库监控或迅雷桥接在运行；桌面入口未更改。'}
        if ($command -match '(?i)\s-File\s+(?:"([^"]+)"|(\S+))') {
            $scriptFile = if ($Matches[1]) {$Matches[1]} else {$Matches[2]}
            if ($scriptFile -eq $monitor) {$currentWorkers += $proc}
            elseif ([IO.Path]::GetFileName($scriptFile) -eq 'Watch-Library.ps1') {throw '旧版入库监控仍在运行。'}
        }
    }

    if ($VerifyOnly) {
        if ($originalTarget -ne $binary.FullName) {throw '桌面入口与指定版本不同。'}
        if ($RequireRunning) {
            if ($instances.Count -ne 1 -or $currentWorkers.Count -ne 1) {throw '需要一个实际控制中心进程和一个当前入库监控。'}
            $receipt = Get-Content -LiteralPath (Join-Path $settings.state 'library-worker.json') -Raw | ConvertFrom-Json
            $worker = Get-Process -Id $currentWorkers[0].ProcessId -ErrorAction Stop
            $configHash = (Get-FileHash -LiteralPath $settingsPath).Hash
            $manifest = Get-Content -LiteralPath (Join-Path $binary.DirectoryName 'release-manifest.json') -Raw | ConvertFrom-Json
            $expected = @($manifest.files | Where-Object {($_.path -replace '\\','/') -eq 'runtime/settings.json'})
            if ($receipt.pid -ne $worker.Id -or $receipt.started -ne $worker.StartTime.ToUniversalTime().Ticks -or
                $receipt.runtime -ne $runtime -or $receipt.settingsHash -ne $configHash -or
                $expected.Count -ne 1 -or $expected[0].sha256 -ne $configHash) {
                throw '监控身份、已加载配置或发布清单不匹配。'
            }
            return [pscustomobject]@{version=$binary.VersionInfo.ProductVersion;windowPid=$instances[0].ProcessId;
                workerPid=$worker.Id;runtime=$runtime;settingsHash=$configHash;shortcut=$originalTarget}
        }
        return '桌面入口指向指定程序。'
    }

    $suffix = [Guid]::NewGuid().ToString('N')
    $pending = Join-Path $desktop ".avbd-$suffix.lnk"
    $backup = Join-Path $desktop ".avbd-$suffix.bak"
    $committed = $false
    $keepBackup = $false
    try {
        $newLink = $shell.CreateShortcut($pending)
        $newLink.TargetPath = $binary.FullName
        $newLink.Arguments = ''
        $newLink.WorkingDirectory = $binary.DirectoryName
        $newLink.Description = '启动 AVBD 影视工作台和观影模式控制中心'
        $newLink.IconLocation = "$($binary.FullName),0"
        $newLink.Save()
        Assert-ShortcutProperties ($shell.CreateShortcut($pending))
        $pendingHash = (Get-FileHash -LiteralPath $pending).Hash
        if ($existing) {
            if ((Get-FileHash -LiteralPath $linkPath).Hash -ne $originalHash) {throw '快捷方式已被其他操作修改。'}
            [IO.File]::Replace($pending, $linkPath, $backup)
        } else {
            [IO.File]::Move($pending, $linkPath)
        }
        $committed = $true
        Assert-ShortcutProperties ($shell.CreateShortcut($linkPath))
        if ((Get-FileHash -LiteralPath $linkPath).Hash -ne $pendingHash) {throw '快捷方式摘要发生变化。'}
        $linkPath
    } catch {
        if ($committed -or (Test-Path -LiteralPath $backup -PathType Leaf)) {
            try {
                if ($existing) {
                    if ((Get-FileHash -LiteralPath $backup).Hash -ne $originalHash) {throw '原快捷方式备份摘要不一致。'}
                    if ((Get-FileHash -LiteralPath $linkPath).Hash -ne $pendingHash) {throw '快捷方式随后被其他操作修改。'}
                    [IO.File]::Move($backup, $linkPath, $true)
                    if ((Get-FileHash -LiteralPath $linkPath).Hash -ne $originalHash) {throw '原快捷方式恢复核验失败。'}
                } elseif ((Get-FileHash -LiteralPath $linkPath).Hash -eq $pendingHash) {
                    Remove-Item -LiteralPath $linkPath
                }
            } catch {
                $keepBackup = $true
                throw "快捷方式回滚未完成。备份路径 $backup。$($_.Exception.Message)"
            }
        }
        throw
    } finally {
        if (Test-Path -LiteralPath $pending) {Remove-Item -LiteralPath $pending}
        if (!$keepBackup -and (Test-Path -LiteralPath $backup)) {Remove-Item -LiteralPath $backup}
    }
} finally {
    foreach ($lock in $locks) {$lock.Dispose()}
    if ($ownsMutex) {$mutex.ReleaseMutex()}
    if ($mutex) {$mutex.Dispose()}
}
