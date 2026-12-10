#Requires -Version 7.4
param(
    [Parameter(Mandatory)][ValidatePattern('^192\.168\.\d{1,3}\.\d{1,3}$')][string]$LanAddress,
    [Parameter(Mandatory)][ValidatePattern('^192\.168\.\d{1,3}\.\d{1,3}$')][string]$Gateway,
    [Parameter(Mandatory)][string]$EvidenceFile,
    [ValidateRange(1, 25)][int]$Minutes = 12
)

$ErrorActionPreference = 'Stop'
$publicSites = @('http://www.msftconnecttest.com/connecttest.txt', 'https://www.baidu.com/')
$emby = "http://$($LanAddress):8096/emby/System/Info/Public"

function Get-ProbeStatus([string]$Uri, [string]$Method = 'Head') {
    try {
        $response = Invoke-WebRequest -Uri $Uri -Method $Method -NoProxy -MaximumRedirection 0 -TimeoutSec 3 -SkipHttpErrorCheck
        [int]$response.StatusCode
    } catch {
        0
    }
}

$start = [DateTimeOffset]::Now
$deadline = $start.AddMinutes($Minutes)
$ping = [Net.NetworkInformation.Ping]::new()
$writer = [IO.StreamWriter]::new(
    [IO.File]::Open($EvidenceFile, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::Read)
)
$writer.AutoFlush = $true
$previous = ''
$initialWan = $false
$offlineStreak = 0
$restoredStreak = 0
$offlineSeen = $false
try {
    do {
        $localAddress = Get-NetIPAddress -IPAddress $LanAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue
        $netAdapter = if ($localAddress) {
            Get-NetAdapter -ErrorAction SilentlyContinue | Where-Object ifIndex -eq $localAddress.InterfaceIndex
        }
        $gatewayStatus = try { [string]$ping.Send($Gateway, 750).Status } catch { 'Error' }
        $lanHttp = Get-ProbeStatus $emby 'Get'
        $external = @($publicSites | ForEach-Object { Get-ProbeStatus $_ })
        $result = if ($lanHttp -ne 200 -or $netAdapter.Status -ne 'Up') {
            'LAN_NOT_VERIFIED'
        } elseif ($external[0] -eq 200 -and $external[1] -eq 200) {
            'LAN_AND_WAN_UP'
        } elseif ($external[0] -eq 0 -and $external[1] -eq 0) {
            'LAN_UP_PUBLIC_PROBES_DOWN'
        } else {
            'WAN_INCONCLUSIVE'
        }
        $row = [ordered]@{
            At = [DateTimeOffset]::Now.ToString('o')
            State = $result
            AdapterUp = $netAdapter.Status -eq 'Up'
            Gateway = $gatewayStatus
            LanEmbyHttp = $lanHttp
            PublicProbeHttp = $external
        }
        $writer.WriteLine(($row | ConvertTo-Json -Compress))
        if ($result -ne $previous) {
            Write-Output "$($row.At) $result gateway=$gatewayStatus"
            $previous = $result
        }
        if (!$initialWan -and $result -eq 'LAN_AND_WAN_UP') { $initialWan = $true }
        if ($initialWan -and $result -eq 'LAN_UP_PUBLIC_PROBES_DOWN') {
            $offlineStreak++
            if ($offlineStreak -ge 2) { $offlineSeen = $true }
        } else {
            $offlineStreak = 0
        }
        if ($offlineSeen -and $result -eq 'LAN_AND_WAN_UP') {
            $restoredStreak++
            if ($restoredStreak -ge 6) { break }
        } else {
            $restoredStreak = 0
        }
        Start-Sleep -Seconds 5
    } while ([DateTimeOffset]::Now -lt $deadline)
    Write-Output "Online baseline=$initialWan verified consecutive offline=$offlineSeen restored samples=$restoredStreak"
} finally {
    $ping.Dispose()
    $writer.Dispose()
}
