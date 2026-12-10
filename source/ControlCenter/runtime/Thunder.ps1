function Get-ThunderVideos([string]$Key) {
    if (!$settings.thunderRoot -or !(Test-Path -LiteralPath (Join-Path $settings.thunderRoot 'Data\tasks.sqlite'))) { return }
    $arguments = @('-B',(Join-Path $script:runtimeRoot 'thunder_proofs.py'),$settings.thunderRoot)
    if ($Key) { $arguments += $Key }
    $json = Invoke-Native (Get-Command python.exe).Source $arguments 10
    foreach ($item in @($json | ConvertFrom-Json -AsHashtable)) { if ($item) { $item } }
}

function Get-ThunderStatus {
    $entry = Join-Path $script:runtimeRoot 'thunder\Lab.ps1'
    if (!$settings.thunderRoot -or !(Test-Path -LiteralPath $entry)) {
        return @{running=$false; online=$false; tasks=@()}
    }
    try { return (& $entry -Action Status -Production | ConvertFrom-Json -AsHashtable) }
    catch { return @{running=$true;online=$false;tasks=@();error='项目桥接暂未响应'} }
}

function Start-Thunder([string]$Gateway,[bool]$Offline) {
    try {
        $entry = Join-Path $script:runtimeRoot 'thunder\Lab.ps1'
        if (!$settings.thunderRoot -or !(Test-Path -LiteralPath (Join-Path $settings.thunderRoot 'Data\bridge.dpapi'))) { throw '缺少迅雷桥接配置' }
        if ($Offline) { & $entry -Action Configure -Production -AdapterAddress $Gateway | Out-Null }
        $bridge = Get-ThunderStatus
        if ($bridge.error) { throw $bridge.error }
        if ($bridge.running) { return }
        $route = Invoke-Ubuntu @('ip','-4','route','get',$Gateway) 8
        if ($route -notmatch '\bsrc ([0-9.]+)\b') { throw 'missing dedicated guest address' }
        & $entry -Action Start -Production -AdapterAddress $Gateway -AdapterPeer $Matches[1] | Out-Null
        if (!(Get-ThunderStatus).running) { throw 'no bridge listener' }
    } catch { Fail ('[THUNDER] 迅雷桥接启动失败。' + $_.Exception.Message) }
}

function Stop-Thunder {
    $state=Get-ThunderStatus
    if (!$state.running) { return }
    $active=@($state.tasks | Where-Object state -NotIn @('COMPLETED','FAILED','CANCELLED'))
    if ($active.Count) {
        $script:thunderNotice = "桥接任务记录已保留，其中 $($active.Count) 项尚未完成。"
        Write-Log 'Thunder' $script:thunderNotice
    }
    & (Join-Path $script:runtimeRoot 'thunder\Lab.ps1') -Action Stop -Production | Out-Null
    if ((Get-ThunderStatus).running) { Fail '[THUNDER] 桥接尚未退出。' }
}
