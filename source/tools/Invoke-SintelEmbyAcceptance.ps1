#Requires -Version 7.4
$ErrorActionPreference = 'Stop'
$server = 'http://127.0.0.1:8096/emby'
$movie = 'D:\MediaLibrary\Library\Sintel (2010) - AVBD BT\Sintel (2010).mp4'
$pending = 'D:\MediaLibrary\Logs\avbd-sintel-library-refresh-pending.json'
$emby = 'D:\Applications\Emby\system'
$videoSha = '1DC6F2CA9762DFCC7D1B1843129A3E4F351D1FE935DEA2241C7B359C11EBC1D8'
$deviceId = 'avbd-sintel-' + [Guid]::NewGuid().ToString('N')
$headers = @{ Authorization = "Emby Client=""AVBD Acceptance"", Device=""Local PowerShell"", DeviceId=""$deviceId"", Version=""1.0""" }

function Send-Emby([string]$Path, [string]$Method = 'GET', $Payload, [string]$Range) {
    $request = @{
        Uri = $server + $Path
        Method = $Method
        Headers = $headers.Clone()
        NoProxy = $true
        SkipHttpErrorCheck = $true
        MaximumRedirection = 0
        TimeoutSec = 8
    }
    if ($null -ne $Payload) {
        $request.ContentType = 'application/json'
        $request.Body = $Payload | ConvertTo-Json -Depth 8 -Compress
    }
    if ($Range) { $request.Headers.Range = $Range }
    Invoke-WebRequest @request
}

function Connect-ValidationSession {
    $name = Read-Host 'Emby 本机账户名'
    $password = Read-Host 'Emby 本机密码（输入隐藏）' -AsSecureString
    $buffer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($password)
    try {
        $response = Send-Emby '/Users/AuthenticateByName' POST @{
            Username = $name
            Pw = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($buffer)
        }
        if ($response.StatusCode -ne 200) { throw "Emby 登录失败，HTTP $($response.StatusCode)" }
        $identity = $response.Content | ConvertFrom-Json
        if (!$identity.AccessToken -or $identity.User.Id -notmatch '^[A-Za-z0-9-]+$') {
            throw 'Emby 登录响应不完整。'
        }
        $headers['X-Emby-Token'] = $identity.AccessToken
        return $identity.User.Id
    } finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($buffer)
        $password.Dispose()
    }
}

function Find-PublishedItem([string]$AccountId) {
    $query = "/Users/$AccountId/Items?Recursive=true&IncludeItemTypes=Movie&SearchTerm=Sintel&Fields=Path,MediaSources,MediaStreams"
    $deadline = [DateTimeOffset]::UtcNow.AddSeconds(50)
    do {
        $response = Send-Emby $query
        if ($response.StatusCode -ne 200) { throw "Emby 条目查询 HTTP $($response.StatusCode)" }
        $items = @(($response.Content | ConvertFrom-Json).Items | Where-Object Path -eq $movie)
        if ($items.Count -eq 1) { return $items[0] }
        Start-Sleep -Seconds 2
    } while ([DateTimeOffset]::UtcNow -lt $deadline)
    throw 'Emby 尚未检出整理后的确切视频路径。保留待刷新标记。'
}

function Test-SubtitleTracks($Source, [string]$ItemId) {
    $sourceId = [Uri]::EscapeDataString($Source.Id)
    foreach ($language in @('zh-CN', 'zh-TW')) {
        $target = [IO.Path]::ChangeExtension($movie, "$language.srt")
        $track = @($Source.MediaStreams | Where-Object {
            $_.Type -eq 'Subtitle' -and $_.IsExternal -and $_.Path -eq $target
        })
        if ($track.Count -ne 1) { throw "Emby 未识别外挂字幕 $language。" }
        $index = $track[0].Index
        $response = Send-Emby "/Videos/$ItemId/$sourceId/Subtitles/$index/Stream.srt"
        $srt = [Text.Encoding]::UTF8.GetString($response.RawContentStream.ToArray())
        $cueCount = [regex]::Matches($srt, '(?m)^\d\d:\d\d:\d\d[,.]\d{3}\s+-->').Count
        if ($response.StatusCode -ne 200 -or $cueCount -ne 26) {
            throw "Emby 字幕验证失败 $language，HTTP $($response.StatusCode)，条数 $cueCount。"
        }
        [pscustomobject]@{ Language = $language; Index = $index; Code = 200; Cues = $cueCount }
    }
}

function Test-OriginalRanges([string]$ItemId) {
    $ffprobe = Join-Path $emby 'ffprobe.exe'
    $ffArgs = @('-v', 'error', '-select_streams', 'v:0', '-show_packets', '-show_entries', 'packet=pts_time,pos,flags', '-of', 'json', $movie)
    $probe = & $ffprobe @ffArgs | ConvertFrom-Json
    $keys = @($probe.packets | Where-Object { $_.flags -like '*K*' -and $_.pos -match '^\d+$' })
    if ($LASTEXITCODE -ne 0 -or !$keys.Count) { throw '无法读取视频关键帧。' }
    $file = [IO.File]::OpenRead($movie)
    try {
        foreach ($percent in @(0, 25, 50, 60, 50, 75, 90, 25, 90, 50)) {
            $frame = $keys | Where-Object { [double]$_.pts_time -le 888.064 * $percent / 100 } | Select-Object -Last 1
            if (!$frame) { $frame = $keys[0] }
            $offset = [long]$frame.pos
            $size = [int][Math]::Min(32768, $file.Length - $offset)
            [void]$file.Seek($offset, [IO.SeekOrigin]::Begin)
            $local = [byte[]]::new($size)
            $file.ReadExactly($local)
            $clock = [Diagnostics.Stopwatch]::StartNew()
            $request = Send-Emby "/Videos/$ItemId/original.mp4" -Range "bytes=$offset-$($offset + $size - 1)"
            $clock.Stop()
            $actual = $request.RawContentStream.ToArray()
            if ($request.StatusCode -ne 206 -or ($request.Headers['Content-Range'] -join '') -notlike "bytes $offset-*" -or
                [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($actual)) -ne
                [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($local))) {
                throw "原始文件 Range 验证失败，位置 $percent%。"
            }
            [pscustomobject]@{ Percent = $percent; KeyframeSeconds = [double]$frame.pts_time
                Bytes = $actual.Length; Code = 206; Milliseconds = $clock.ElapsedMilliseconds }
        }
    } finally { $file.Dispose() }
}

$movieFile = Get-Item -LiteralPath $movie
if ($movieFile.Attributes -band [IO.FileAttributes]::ReparsePoint -or (Get-FileHash -LiteralPath $movie).Hash -ne $videoSha) {
    throw '整理后的影片路径或版本与已核验样片不同。'
}
$check = Send-Emby '/System/Info/Public'
if ($check.StatusCode -ne 200 -or ($check.Content | ConvertFrom-Json).Id -ne '9fcc979f7f1d444cb496b0041c8c9150') {
    throw 'Emby 原实例尚未通过健康检查。'
}
$marker = if (Test-Path -LiteralPath $pending) { Get-Content -LiteralPath $pending -Raw }
$evidence = $null
try {
    $account = Connect-ValidationSession
    $refresh = Send-Emby '/Library/Media/Updated' POST @{ Updates = @(@{ Path = $movie; UpdateType = 'Created' }) }
    if ($refresh.StatusCode -notin @(200, 204)) { throw "Emby 定向刷新 HTTP $($refresh.StatusCode)" }
    $item = Find-PublishedItem $account
    $id = $item.Id
    if ($id -notmatch '^[A-Za-z0-9-]+$') { throw 'Emby 条目标识不符合预期。' }
    $playback = Send-Emby "/Items/$id/PlaybackInfo?UserId=$account"
    if ($playback.StatusCode -ne 200) { throw "Emby 播放信息 HTTP $($playback.StatusCode)" }
    $sources = @(($playback.Content | ConvertFrom-Json).MediaSources | Where-Object Path -eq $movie)
    if ($sources.Count -ne 1 -or !$sources[0].SupportsDirectPlay) { throw '该媒体源未报告可直接播放。' }
    $poster = Send-Emby "/Items/$id/Images/Primary"
    if ($poster.StatusCode -ne 200 -or ($poster.Headers['Content-Type'] -join ',') -notmatch '^image/') {
        throw 'Emby 未返回影片主图。'
    }
    $tracks = @(Test-SubtitleTracks $sources[0] $id)
    $ranges = @(Test-OriginalRanges $id)
    $evidence = [ordered]@{
        At = [DateTimeOffset]::Now.ToString('o'); ItemId = $id; MediaPath = $movie
        Refresh = $refresh.StatusCode; Title = $item.Name; Year = $item.ProductionYear
        SupportsDirectPlay = $sources[0].SupportsDirectPlay; Poster = $poster.StatusCode
        Subtitles = $tracks; OriginalFileRanges = $ranges
    }
    if ($marker -and (Get-Content -LiteralPath $pending -Raw) -eq $marker) {
        $state = $marker | ConvertFrom-Json -AsHashtable
        if ($state.path -eq $movie -and $state.library_refresh_pending) {
            $state.library_refresh_pending = $false
            $state.verified_utc = [DateTimeOffset]::UtcNow.ToString('o')
            $state.emby_item_id = $id
            $stage = "$pending.$([Guid]::NewGuid().ToString('N')).tmp"
            try {
                [IO.File]::WriteAllText($stage, ($state | ConvertTo-Json -Compress))
                [IO.File]::Move($stage, $pending, $true)
            } finally {
                if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage }
            }
        }
    }
} finally {
    if ($headers.ContainsKey('X-Emby-Token')) {
        try {
            $logout = Send-Emby '/Sessions/Logout' POST
            Write-Host "本次独立会话退出 HTTP $($logout.StatusCode)"
        } finally { $headers.Remove('X-Emby-Token') }
    }
}
if ($evidence) {
    $file = 'Sintel-Emby-API-' + [DateTimeOffset]::Now.ToString('yyyyMMdd-HHmmss-fff') + '.json'
    $output = Join-Path (Split-Path -Parent $PSScriptRoot) $file
    $evidence | ConvertTo-Json -Depth 7 | Set-Content -LiteralPath $output -Encoding utf8NoBOM
    Write-Host "Emby 验收证据已保存 $output"
}
