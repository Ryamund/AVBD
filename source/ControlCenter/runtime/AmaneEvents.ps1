# Used inside the existing library worker. No token or raw event is written to disk.
function New-AmaneEventSocket {
    @{ socket=$null; connect=$null; connectTimeout=$null; receive=$null; next=[DateTimeOffset]::MinValue;
       delay=1; buffer=[byte[]]::new(8192); message=[IO.MemoryStream]::new(); connected=$false; connectedAt=$null; apiBase=$null }
}

function Close-AmaneEventSocket($State) {
    if ($State.socket) { $State.socket.Abort(); $State.socket.Dispose() }
    if ($State.connectTimeout) { $State.connectTimeout.Dispose() }
    $State.socket=$null
    $State.connect=$null
    $State.connectTimeout=$null
    $State.receive=$null
    $State.connected=$false
    $State.connectedAt=$null
    $State.message.SetLength(0)
}

function Get-AmaneEventApiBase([Uri]$Base) {
    if (!$base.IsLoopback -or $base.Scheme -notin 'http','https' -or $base.UserInfo -or $base.Query -or $base.Fragment) {
        Fail '[AMANE] 事件订阅仅接受本机已配置实例。'
    }
    $target=[UriBuilder]::new($base)
    $path=$base.AbsolutePath.TrimEnd('/')
    if (!$path) {
        # An origin-only setting uses the existing REST adapter to discover the published API mount.
        $schema=Get-Amane 'docs/openapi.json'
        $desktop=@($schema.paths.PSObject.Properties | Where-Object {
            $_.Name -cmatch '^/[a-z0-9][a-z0-9/-]*/system/desktop$' -and $_.Value.get.operationId -ceq 'desktop_info'
        })
        if ($desktop.Count -ne 1) { Fail '[AMANE] OpenAPI 未给出唯一的桌面实例路由。' }
        $path=$desktop[0].Name.Substring(0,$desktop[0].Name.Length-'/system/desktop'.Length)
    }
    $target.Path=$path+'/'
    return $target.Uri
}

function Get-AmaneEventUri([Uri]$ApiBase) {
    $target=[UriBuilder]::new([Uri]::new($ApiBase,'ws'))
    $target.Scheme=if ($ApiBase.Scheme -eq 'https') { 'wss' } else { 'ws' }
    return $target.Uri
}

function Start-AmaneEventSocket($State) {
    $tokenPath=Join-Path $settings.amaneData 'token'
    $token=if ([IO.File]::Exists($tokenPath)) { [IO.File]::ReadAllText($tokenPath).Trim() }
    $authenticated=$token -and $token -cne 'off'
    $originOnly=([Uri]$settings.amaneUrl).AbsolutePath -eq '/'
    if ($originOnly -and !$authenticated) {
        Fail '[AMANE] 无令牌模式需要在 amaneUrl 指定完整 API 基址。'
    }
    if (!$State.apiBase) { $State.apiBase=Get-AmaneEventApiBase $settings.amaneUrl }
    if ($originOnly -and $authenticated) {
        [void](Assert-AmaneInstance)
    }
    $apiBase=$State.apiBase
    if (!$originOnly -or !$authenticated) {
        $desktop=[Uri]::new($apiBase,'system/desktop')
        $headers=if ($authenticated) { @{Authorization="Bearer $token"} } else { @{} }
        $reply=Request-Local ($desktop.GetLeftPart([UriPartial]::Authority)) $desktop.AbsolutePath -Headers $headers
        if ([int]$reply.StatusCode -ne 200) {
            $problem=[IO.IOException]::new('Amane desktop identity check rejected')
            $problem.Data['HttpStatus']=[int]$reply.StatusCode
            throw $problem
        }
        if (($reply.Content | ConvertFrom-Json).data_dir -ne $settings.amaneData) {
            Fail '[AMANE] 未认证实例的数据目录与项目不一致。'
        }
    }
    $State.socket=[Net.WebSockets.ClientWebSocket]::new()
    $State.socket.Options.Proxy=$null
    $State.socket.Options.KeepAliveInterval=[TimeSpan]::FromSeconds(20)
    $State.socket.Options.CollectHttpResponseDetails=$true
    if ($authenticated) {
        $State.socket.Options.Cookies=[Net.CookieContainer]::new()
        $State.socket.Options.Cookies.Add($apiBase,[Net.Cookie]::new('amane_token',$token,'/'))
    }
    $State.connectTimeout=[Threading.CancellationTokenSource]::new([TimeSpan]::FromSeconds(5))
    $State.connect=$State.socket.ConnectAsync((Get-AmaneEventUri $apiBase),$State.connectTimeout.Token)
}

function Test-AmaneEventEnvelope($Event) {
    $data=$Event.data
    if ($data -isnot [Collections.IDictionary] -or !$Event.timestamp) { return $false }
    switch ($Event.type) {
        { $_ -in 'file.discovered','file.removed' } {
            return ($data.path -is [string] -and $data.path.Length -gt 0 -and $data.media_file_id -is [long] -and
                $data.media_file_id -match '^[1-9][0-9]{0,17}$')
        }
        { $_ -in 'task.started','task.completed','task.failed','task.progress' } {
            if ($data.task_id -isnot [long] -or $data.task_id -notmatch '^[1-9][0-9]{0,17}$') { return $false }
            if ($_ -eq 'task.progress') {
                return ($data.current -is [long] -and $data.total -is [long] -and $data.message -is [string])
            }
            return ($data.type -is [string] -and $data.type.Length -gt 0 -and
                ($_ -ne 'task.failed' -or $data.error -is [string]))
        }
    }
    return $false
}

function Read-AmaneEventSocket($State) {
    $now=[DateTimeOffset]::UtcNow
    try {
        if (!$State.socket) {
            if ($now -lt $State.next) { return }
            Start-AmaneEventSocket $State
        }
        if ($State.connect) {
            if (!$State.connect.IsCompleted) { return }
            [void]$State.connect.GetAwaiter().GetResult()
            $State.connect=$null
            $State.connectTimeout.Dispose()
            $State.connectTimeout=$null
            $State.connected=$true
            $State.connectedAt=$now
            @{type='connection.ready';timestamp=$now.ToString('o')}
        }
        for ($n=0; $n -lt 32; $n++) {
            if (!$State.receive) {
                $segment=[ArraySegment[byte]]::new($State.buffer)
                $State.receive=$State.socket.ReceiveAsync($segment,[Threading.CancellationToken]::None)
            }
            if (!$State.receive.IsCompleted) { break }
            $part=$State.receive.GetAwaiter().GetResult()
            $State.receive=$null
            if ($part.MessageType -eq [Net.WebSockets.WebSocketMessageType]::Close) {
                throw [IO.IOException]::new('Amane WebSocket closed')
            }
            if ($part.MessageType -ne [Net.WebSockets.WebSocketMessageType]::Text -or
                $State.message.Length + $part.Count -gt 65536) { throw [IO.IOException]::new('Invalid Amane event frame') }
            $State.message.Write($State.buffer,0,$part.Count)
            if (!$part.EndOfMessage) { continue }
            $raw=[Text.Encoding]::UTF8.GetString($State.message.GetBuffer(),0,[int]$State.message.Length)
            $State.message.SetLength(0)
            try {
                $event=ConvertFrom-Json -InputObject $raw -AsHashtable -Depth 12
                if (Test-AmaneEventEnvelope $event) { $event }
            } catch { continue }
        }
    } catch {
        $wasConnected=$State.connected
        $errorType=$_.Exception.GetBaseException()
        $status=if (!$wasConnected -and $State.socket) { [int]$State.socket.HttpStatusCode } else { 0 }
        if (!$status -and $_.Exception.Data['HttpStatus']) { $status=[int]$_.Exception.Data['HttpStatus'] }
        if (!$status -and $_.Exception.Message -match '\[AMANE\].*HTTP ([1-5][0-9]{2})\b') { $status=[int]$Matches[1] }
        $reason=if ($status -ge 300) { "HTTP $status $([Net.HttpStatusCode]$status)" }
            elseif ($wasConnected -and $State.socket.CloseStatus) { "远端关闭 $($State.socket.CloseStatus)" }
            elseif ($errorType -is [Net.Sockets.SocketException]) { [string]$errorType.SocketErrorCode }
            elseif ($errorType -is [Net.WebSockets.WebSocketException]) { [string]$errorType.WebSocketErrorCode }
            elseif ($errorType -is [OperationCanceledException]) { '握手超时' }
            elseif ($errorType.Message.StartsWith('[AMANE] ',[StringComparison]::Ordinal)) { $errorType.Message }
            else { $errorType.GetType().Name }
        if ($wasConnected -and $now -ge $State.connectedAt.AddSeconds(30)) { $State.delay=1 }
        Close-AmaneEventSocket $State
        $State.next=$now.AddSeconds($State.delay)
        try { Write-Log 'Amane' "事件连接未建立或已断开（$reason），$($State.delay) 秒后重连。" } catch {}
        $State.delay=[Math]::Min($State.delay*2,30)
        if ($wasConnected) { @{type='connection.lost';timestamp=$now.ToString('o')} }
    }
}
