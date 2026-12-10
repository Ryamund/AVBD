[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('Init','Start','Pair','Status','Retry','CopyAdapterAuth','Stop','Configure','RemoveConfig')][string]$Action,
    [ValidatePattern('^[a-f0-9]{40}$')][string]$TaskHash,
    [string]$AdapterAddress='127.0.0.1',
    [string]$AdapterPeer='127.0.0.1',
    [switch]$Production
)

$ErrorActionPreference='Stop'
$labPath='D:\AVBD-DownloaderLab\XunleiBridge'
$rootPath=if($Production){'D:\MediaLibrary\Downloads\WindowsThunder'}else{$labPath}
$data=Join-Path $rootPath Data
$keyFile=Join-Path $data 'bridge.dpapi'
$pidFile=Join-Path $data 'bridge.pid'
$program=Join-Path $(if($Production){$PSScriptRoot}else{$rootPath}) bridge.py
$python=(Get-Command python.exe -ErrorAction Stop).Source

function Read-Keys {
    $protected=(Get-Content -LiteralPath $keyFile -Raw).Trim() | ConvertTo-SecureString
    ([pscredential]::new('local',$protected)).GetNetworkCredential().Password | ConvertFrom-Json
}

function Get-Bridge {
    $owners=@(Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object {
        $_.ExecutablePath -eq $python -and $_.CommandLine -and
        $_.CommandLine.Contains($program,[StringComparison]::OrdinalIgnoreCase) -and
        $_.CommandLine.Contains("--root $rootPath",[StringComparison]::OrdinalIgnoreCase)
    })
    if ($owners.Count -gt 1) { throw '[THUNDER] 有多个项目桥接实例，无法唯一确认。' }
    if ($owners) { Get-Process -Id $owners[0].ProcessId -ErrorAction SilentlyContinue }
}

switch ($Action) {
    {$_ -in 'Configure','RemoveConfig'} {
        if(!$Production){throw 'Configuration requires production scope'}
        $env:WSL_UTF8='1'
        $running= @(& wsl.exe --list --running --quiet | ForEach-Object {$_.Trim()})
        if($LASTEXITCODE){throw 'Cannot check WSL'}
        if($running -contains 'Ubuntu-24.04'){
            $active=& wsl.exe -d Ubuntu-24.04 -u root -- systemctl is-active docker
            if($active -eq 'active'){
                $ids=& wsl.exe -d Ubuntu-24.04 -u root -- docker ps --filter 'name=^/avbd-avdb-1$' -q
                if($LASTEXITCODE -or $ids){throw 'Production AVdb must be stopped before changing downloader configuration.'}
            }elseif($active -notin 'inactive','failed'){throw 'Unknown Docker state.'}
        }
        try {
            $env:AVBD_XL_AVDB=(Read-Keys).avdb
            & $python -B (Join-Path $PSScriptRoot 'configure_thunder.py') 'D:\DockerData\AVdb\data\avdb.db' $data $AdapterAddress $Action
            if($LASTEXITCODE){throw 'AVdb configuration reconciliation failed.'}
        }finally{Remove-Item Env:AVBD_XL_AVDB -ErrorAction SilentlyContinue}
    }
    'Init' {
        $labParent=Get-Item -LiteralPath (Split-Path -Parent $rootPath)
        for($p=$labParent;$p;$p=$p.Parent){if ($p.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Unexpected parent.' }}
        foreach ($folder in @($rootPath)+@('Data','Logs','Incomplete','Completed','miniapp' | ForEach-Object {Join-Path $rootPath $_})) {
            $item=New-Item -ItemType Directory -Path $folder -Force
            if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Unexpected lab directory.' }
        }
        $user=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
        foreach ($folder in $data,(Join-Path $rootPath Logs)) {
            & icacls.exe $folder /inheritance:r /grant:r ('*'+$user+':(OI)(CI)F') '*S-1-5-18:(OI)(CI)F' | Out-Null
            if ($LASTEXITCODE) { throw 'Could not restrict lab directory permissions.' }
        }
        if($Production){
            if(!(Test-Path -LiteralPath (Join-Path $rootPath 'dependencies'))){
                Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'dependencies') -Destination (Join-Path $rootPath 'dependencies') -Recurse
            }
            if(!(Test-Path -LiteralPath (Join-Path $rootPath 'fixtures.json'))){[IO.File]::WriteAllText((Join-Path $rootPath 'fixtures.json'),'[]')}
        }else{
        foreach ($name in 'bridge.py','torrent_metadata.py','fixtures.json','Lab.ps1','intake.py','Run-IntakeLab.ps1','Refresh-EmbyLab.ps1') {
            $source=Join-Path $PSScriptRoot $name
            $target=Join-Path $rootPath $name
            if ([IO.Path]::GetFullPath($source) -ne [IO.Path]::GetFullPath($target)) {
                Copy-Item -LiteralPath $source -Destination $target
            }
        }
        foreach ($name in 'manifest.json','index.html','worker.js') {
            Copy-Item -LiteralPath (Join-Path $PSScriptRoot "miniapp\$name") -Destination (Join-Path $rootPath "miniapp\$name")
        }
        }
        if (!(Test-Path -LiteralPath $keyFile)) {
            $keys=[ordered]@{}
            foreach ($name in 'avdb','pan','pair','worker') {
                $bytes=New-Object byte[] 32
                $rng=[Security.Cryptography.RandomNumberGenerator]::Create()
                try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
                $keys[$name]=[BitConverter]::ToString($bytes).Replace('-','').ToLowerInvariant()
            }
            if($Production -and (Test-Path -LiteralPath (Join-Path $labPath 'Data\bridge.dpapi'))){
                $old=(Get-Content -LiteralPath (Join-Path $labPath 'Data\bridge.dpapi') -Raw).Trim() | ConvertTo-SecureString
                $oldWorker=(([pscredential]::new('local',$old)).GetNetworkCredential().Password | ConvertFrom-Json).worker
                $hmac=[Security.Cryptography.HMACSHA256]::new([Text.Encoding]::UTF8.GetBytes($oldWorker))
                try{$keys.device=[Convert]::ToHexString($hmac.ComputeHash([Text.Encoding]::UTF8.GetBytes('miniapp-device-v1'))).ToLowerInvariant()}
                finally{$hmac.Dispose()}
            }
            $secure=ConvertTo-SecureString -String ($keys | ConvertTo-Json -Compress) -AsPlainText -Force
            ConvertFrom-SecureString $secure | Set-Content -LiteralPath $keyFile -Encoding ascii
        }
        'Lab files prepared'
    }
    'Start' {
        if (Get-Bridge) { throw 'Bridge already running.' }
        if ($AdapterAddress -ne '127.0.0.1') {
            $nic=@(Get-NetIPAddress -IPAddress $AdapterAddress -AddressFamily IPv4 |
                Where-Object InterfaceAlias -Like 'vEthernet (WSL*')
            if ($nic.Count -ne 1 -or $AdapterPeer -eq $AdapterAddress -or $AdapterPeer -eq '127.0.0.1') {
                throw 'The server address must be on the Windows WSL adapter, with one distinct WSL guest IP.'
            }
        } elseif ($AdapterPeer -ne '127.0.0.1') { throw 'Invalid loopback scope.' }
        $keys=Read-Keys
        try {
            foreach ($name in 'avdb','pan','pair','worker','device') {
                [Environment]::SetEnvironmentVariable(('AVBD_XL_'+$name.ToUpperInvariant()),$keys.$name,'Process')
            }
            $start=@{
                FilePath=$python
                ArgumentList=@('-B',('"' + $program + '"'),'--root',$rootPath,'--adapter-address',$AdapterAddress,'--adapter-peer',$AdapterPeer)
                WindowStyle='Hidden'
                PassThru=$true
                RedirectStandardOutput=(Join-Path $rootPath 'Logs\bridge.out.log')
                RedirectStandardError=(Join-Path $rootPath 'Logs\bridge.err.log')
            }
            $owner=Start-Process @start
        } finally {
            foreach ($name in 'avdb','pan','pair','worker','device') {
                [Environment]::SetEnvironmentVariable(('AVBD_XL_'+$name.ToUpperInvariant()),$null,'Process')
            }
        }
        Set-Content -LiteralPath $pidFile -Value $owner.Id -Encoding ascii
        Start-Sleep -Milliseconds 350
        if (!(Get-Bridge)) { throw 'Bridge process did not start. Check the lab logs.' }
        'Bridge started'
    }
    'Pair' {
        $headers=@{Authorization=('Bearer '+(Read-Keys).worker)}
        $reply=Invoke-RestMethod 'http://127.0.0.1:18762/worker/invitation' -Method Post -NoProxy -Headers $headers -TimeoutSec 4
        Set-Clipboard -Value $reply.code
        'One-time code copied. Valid for five minutes.'
    }
    'CopyAdapterAuth' {
        Set-Clipboard -Value ('Bearer '+(Read-Keys).avdb)
        'Adapter authorization copied locally.'
    }
    'Retry' {
        if (!$TaskHash -or !(Get-Bridge)) { throw '迅雷桥接未运行或缺少资源哈希' }
        $headers=@{Authorization=('Bearer '+(Read-Keys).worker)}
        $reply=Invoke-RestMethod 'http://127.0.0.1:18762/worker/retry' -Method Post -NoProxy -TimeoutSec 20 -Headers $headers -ContentType 'application/json' -Body (@{hash=$TaskHash}|ConvertTo-Json -Compress)
        if($reply.xunlei_id -and $reply.state -ne 'UNKNOWN'){"已确认迅雷任务 $($reply.xunlei_id)"}else{'已请求核对迅雷原生任务列表。结果见任务详情。'}
    }
    'Status' {
        if(!(Get-Bridge)){return '{"running":false,"online":false,"tasks":[]}'}
        $headers=@{Authorization=('Bearer '+(Read-Keys).worker)}
        Invoke-RestMethod 'http://127.0.0.1:18762/worker/status' -NoProxy -TimeoutSec 4 -Headers $headers |
            ConvertTo-Json -Depth 12
    }
    'Stop' {
        $owner=Get-Bridge
        if ($owner) {
            $headers=@{Authorization=('Bearer '+(Read-Keys).worker)}
            for ($attempt=1; $attempt -le 3 -and !$owner.HasExited; $attempt++) {
                $reason='停止接口连接失败或超过 4 秒'
                $status=0
                try {
                    $response=Invoke-WebRequest 'http://127.0.0.1:18762/worker/stop' -Method Post -NoProxy -Headers $headers -TimeoutSec 4 -SkipHttpErrorCheck -MaximumRedirection 0
                    $status=[int]$response.StatusCode
                    $reason="停止接口返回 HTTP $status"
                    if ($status -eq 409) { $reason+='，桥接仍在提交或校验' }
                } catch { $reason+="（$($_.Exception.GetType().Name)）" }
                if ($status -in 200,202) {
                    if (!$owner.WaitForExit(18000)) { throw '[THUNDER] 桥接已接收停止请求，仍在结束文件校验或处理在途请求。请重试停止剩余服务。' }
                    break
                }
                if ($owner.WaitForExit(700)) { break }
                if ($attempt -eq 3 -or $status -notin 0,409,502,503,504) { throw "[THUNDER] $reason。请重试停止剩余服务。" }
            }
        }
        if (Get-Bridge) { throw '[THUNDER] 项目桥接进程仍在运行。' }
        if ($owner -and @(Get-NetTCPConnection -State Listen -OwningProcess $owner.Id -ErrorAction SilentlyContinue).Count) {
            throw '[THUNDER] 退出后的桥接监听仍未释放。'
        }
        'Bridge stopped'
    }
}
