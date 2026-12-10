[CmdletBinding()]
param()
$ErrorActionPreference='Stop'
$root='D:\AVBD-DownloaderLab\XunleiBridge'
$pending=Join-Path $root 'Data\emby-refresh-pending.json'
$events=Get-ChildItem -LiteralPath (Join-Path $root Logs) -Filter 'intake-*.json' |
    ForEach-Object { Get-Content -LiteralPath $_.FullName -Raw | ConvertFrom-Json } |
    Where-Object stage -EQ 'done'
if (!$events) { return }
$files=@(Get-ChildItem -LiteralPath (Join-Path $root Library) -File -Recurse | Sort-Object FullName |
    ForEach-Object { $_.FullName+'|'+$_.Length+'|'+$_.LastWriteTimeUtc.Ticks })
$signature=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData([Text.Encoding]::UTF8.GetBytes(($files -join "`n"))))
if (Test-Path -LiteralPath $pending) {
    $old=Get-Content -LiteralPath $pending -Raw | ConvertFrom-Json
    if (!$old.library_refresh_pending -and $old.signature -eq $signature) { return }
}
$state=[ordered]@{library_refresh_pending=$true;signature=$signature;at=[DateTimeOffset]::UtcNow.ToString('o');verifiedItems=@();error=$null}
try {
    Add-Type -AssemblyName System.Security.Cryptography.ProtectedData
    $plain=[Security.Cryptography.ProtectedData]::Unprotect(
        [IO.File]::ReadAllBytes((Join-Path $root 'Data\emby-session.dpapi')),$null,'CurrentUser')
    try { $headers=@{'X-Emby-Token'=[Text.Encoding]::UTF8.GetString($plain)} }
    finally { [Array]::Clear($plain) }
    $base='http://127.0.0.1:8096/emby'
    $libraries=Invoke-RestMethod "$base/Library/VirtualFolders" -Headers $headers -NoProxy -TimeoutSec 5
    $library=@($libraries | Where-Object {
        $_.Name -eq 'AVBD 迅雷隔离验收' -and @($_.Locations).Count -eq 1 -and
        $_.Locations[0] -eq (Join-Path $root Library)
    })
    if ($library.Count -ne 1 -or $library[0].ItemId -notmatch '^\d+$') { throw 'lab-library-identity-mismatch' }
    $id=$library[0].ItemId
    $uri="$base/Items/$id/Refresh?Recursive=true&MetadataRefreshMode=ValidationOnly&ImageRefreshMode=ValidationOnly&ReplaceAllMetadata=false&ReplaceAllImages=false"
    Invoke-WebRequest -Uri $uri -Headers $headers -Method POST -NoProxy -TimeoutSec 8 | Out-Null
    $expected=@($events.published.video)
    $watch=[Diagnostics.Stopwatch]::StartNew()
    do {
        $found=Invoke-RestMethod "$base/Items?ParentId=$id&Recursive=true&IncludeItemTypes=Movie&Fields=Path,MediaStreams" -Headers $headers -NoProxy -TimeoutSec 5
        $matches=@($found.Items | Where-Object Path -In $expected)
        if ($matches.Count -eq $expected.Count) {
            $state.verifiedItems=@($matches | Select-Object Id,Name,Path)
            $state.library_refresh_pending=$false
            break
        }
        Start-Sleep -Seconds 1
    } while ($watch.Elapsed.TotalSeconds -lt 20)
    if ($state.library_refresh_pending) { throw 'refreshed-lab-items-not-visible-before-timeout' }
} catch {
    $state.library_refresh_pending=$true
    # Never serialize HTTP request headers, exception payloads or tokens.
    $state.error='lab refresh unavailable or item verification incomplete'
} finally {
    $headers=$null
    $temp=$pending+'.tmp'
    [IO.File]::WriteAllText($temp,($state|ConvertTo-Json -Depth 8))
    [IO.File]::Move($temp,$pending,$true)
}
$state|ConvertTo-Json -Depth 8
