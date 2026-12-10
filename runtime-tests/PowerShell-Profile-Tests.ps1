#Requires -Version 7.4
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$RuntimeRoot,
    [Parameter(Mandatory)][string]$IdentityLog
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

# The hashes pin the reviewed side-effect boundaries as well as the file identity.
$reviewed = [ordered]@{
    'Control.ps1'   = 'A136543B1F858EAAC5AE23404AB0F25C17BCAC509CDE321D198CD8246833A5B2'
    'Workbench.ps1' = 'DC35F0411F3B63DEB05E184781E464C322BA2A67CD85FCABEC5354517A59A635'
    'Recovery.ps1'  = 'E0A1D4268A56CF181F6E99538739DDCD5F4FB27E61BA19A7C7623FD1E39B8FE4'
    'Intake.ps1'    = '5D380934E4A4D99C9744A38312EB86B33A1A4F7296D5EBBF6C53BCF0950345B9'
    'Library.ps1'   = '952B38BDA00991E6108CBB7BE336BE61807890EE6F672C49DD61AB82EDDFFA74'
    'Thunder.ps1'   = 'CF78A04311E1FA772CCD9CDC31716B2B682DA4BA9A5132D70237D5FD968C98B8'
}

function Assert-Equal($Actual, $Expected) {
    if ($Actual -cne $Expected) { throw "Expected [$Expected], observed [$Actual]." }
}

function Assert-Sequence($Actual, $Expected) {
    Assert-Equal (ConvertTo-Json -InputObject @($Actual) -Compress) (ConvertTo-Json -InputObject @($Expected) -Compress)
}

function Assert-Throws([scriptblock]$Operation, [string]$Message) {
    try { & $Operation }
    catch {
        Assert-Equal $_.Exception.Message $Message
        return
    }
    throw "Expected error [$Message]."
}

function Assert-PlainDirectory([IO.DirectoryInfo]$Directory) {
    for ($current = $Directory; $null -ne $current; $current = $current.Parent) {
        if (!$current.Exists -or ($current.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Expected an existing directory without reparse points: $($current.FullName)"
        }
    }
}

function Get-ControlClause([string]$Name) {
    $dispatches = @($syntax['Control.ps1'].EndBlock.Statements |
        Where-Object { $_ -is [Management.Automation.Language.TryStatementAst] } |
        ForEach-Object { $_.Body.Statements } |
        Where-Object {
            $_ -is [Management.Automation.Language.SwitchStatementAst] -and
            $_.Condition.Extent.Text -ceq '$Action'
        })
    Assert-Equal $dispatches.Count 1
    $clauses = @($dispatches[0].Clauses | Where-Object { $_.Item1.Value -ceq $Name })
    Assert-Equal $clauses.Count 1
    $body = $clauses[0].Item2.Extent.Text
    return [scriptblock]::Create($body.Substring(1, $body.Length - 2))
}

function Invoke-ProfileCase([string]$File, [string]$Id, [scriptblock]$Operation) {
    $target = $targets[$File]
    $target.cases.Add($Id)
    try {
        if ($target.mode -eq 'DIRECT') {
            . $target.path
        }
        & $Operation
        $cases.Add([ordered]@{ id = $Id; passed = $true })
        [Console]::WriteLine("PASS $Id")
    } catch {
        $cases.Add([ordered]@{ id = $Id; passed = $false })
        [Console]::Error.WriteLine("FAIL ${Id}: $_")
        [Console]::Error.WriteLine($_.ScriptStackTrace)
    }
}

function Fail([string]$Message) { throw $Message }

function Test-WorkbenchStart([bool]$Running, [bool]$RejectCompose) {
    $settings = @{ startupSeconds = 7; avdbUrl = 'http://stub.invalid' }
    $probe = @{ calls = 0; events = [Collections.Generic.List[string]]::new() }

    function Start-ProjectWsl { $probe.events.Add('wsl') }
    function Get-WslGateway { $probe.events.Add('gateway'); '192.0.2.1' }
    function Invoke-Ubuntu($Arguments, $Seconds) {
        Assert-Sequence $Arguments @('systemctl', 'start', 'docker.service')
        Assert-Equal $Seconds 30
        $probe.events.Add('docker')
    }
    function Wait-For($Component, $Seconds, $Predicate) {
        Assert-Equal $Seconds 7
        $probe.events.Add("wait:$Component")
        Assert-Equal (& $Predicate) $true
    }
    function Get-DockerState { $probe.events.Add('probe:docker'); 'active' }
    function Invoke-Compose($Arguments, $Seconds) {
        $probe.events.Add("compose:$($Arguments -join ' ')")
        if ($Arguments[0] -eq 'config' -and $RejectCompose) { throw 'invalid compose fixture' }
    }
    function Get-AvdbContainer {
        $probe.events.Add('probe:container')
        $probe.calls++
        return @{ running = ($Running -or $probe.calls -gt 1); healthy = $probe.calls -gt 1 }
    }
    function Start-Thunder($Gateway, $Offline) {
        Assert-Equal $Gateway '192.0.2.1'
        $probe.events.Add("thunder:$Offline")
    }
    function Probe-Http($Base, $Path) {
        Assert-Equal $Base 'http://stub.invalid'
        Assert-Equal $Path '/'
        $probe.events.Add('probe:http')
        return 200
    }
    function Start-Amane { $probe.events.Add('amane') }
    function Start-LibraryWorker { $probe.events.Add('library') }

    $expected = @('wsl', 'gateway', 'docker', 'wait:Docker Engine', 'probe:docker', 'compose:config --quiet')
    if ($RejectCompose) {
        Assert-Throws { Start-Workbench } '[AVDB] Docker Compose 配置检查失败。'
    } else {
        Start-Workbench
        $expected += @('probe:container', "thunder:$(!$Running)")
        if (!$Running) { $expected += 'compose:up -d --pull never --no-build avdb' }
        $expected += @('wait:AVdb 容器及 HTTP', 'probe:container', 'probe:http', 'amane', 'library')
    }
    Assert-Sequence $probe.events $expected
}

if (![IO.Path]::IsPathFullyQualified($RuntimeRoot) -or ![IO.Path]::IsPathFullyQualified($IdentityLog)) {
    throw 'RuntimeRoot and IdentityLog must be absolute paths.'
}
$runtime = [IO.DirectoryInfo]::new($RuntimeRoot)
$identity = [IO.FileInfo]::new($IdentityLog)
Assert-PlainDirectory $runtime
Assert-PlainDirectory $identity.Directory
if ($runtime.Name -cne 'runtime' -or $runtime.Parent.Name -in 'payload-input', 'ControlCenter') {
    throw 'RuntimeRoot must point to the isolated runtime copy.'
}
if ($identity.FullName.StartsWith($runtime.FullName + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase) -or
    $identity.Exists) {
    throw 'IdentityLog must be a new evidence file outside the tested runtime.'
}

$cases = [Collections.Generic.List[object]]::new()
$targets = [ordered]@{}
$syntax = @{}
try {
    foreach ($file in $reviewed.Keys) {
        $path = Join-Path $runtime.FullName $file
        $entry = Get-Item -LiteralPath $path -Force
        if ($entry -isnot [IO.FileInfo] -or ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Expected a regular file: $path"
        }
        $sha256 = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash
        Assert-Equal $sha256 $reviewed[$file]
        $tokens = $null
        $parseErrors = $null
        $ast = [Management.Automation.Language.Parser]::ParseFile($path, [ref]$tokens, [ref]$parseErrors)
        if ($parseErrors.Count -or $ast.Extent.File -cne $entry.FullName) { throw "Cannot verify AST for $path." }
        $mode = 'EXTRACT'
        if ($file -ne 'Control.ps1') {
            $nonDefinitions = @($ast.EndBlock.Statements | Where-Object {
                $_ -isnot [Management.Automation.Language.FunctionDefinitionAst]
            })
            if (!$ast.EndBlock.Statements.Count -or $nonDefinitions.Count -or $ast.EndBlock.Traps.Count -or
                $ast.ParamBlock -or $ast.BeginBlock -or $ast.ProcessBlock -or $ast.CleanBlock -or
                $ast.DynamicParamBlock -or $ast.UsingStatements.Count -or $ast.ScriptRequirements) {
                throw "Refusing to dot-source a script with executable initialization: $path"
            }
            $mode = 'DIRECT'
        }
        $syntax[$file] = $ast
        $targets[$file] = [ordered]@{
            path = $entry.FullName
            profilePath = "runtime/$file"
            sha256 = $sha256
            cases = [Collections.Generic.List[string]]::new()
            mode = $mode
        }
    }

    Invoke-ProfileCase 'Control.ps1' 'ps.control.status-dispatch' {
        $result = @{ data = $null }
        function Get-ProjectStatus { return @{ A = 'RUNNING'; B = 'OFF' } }
        & (Get-ControlClause 'get-status')
        Assert-Equal $result.data.A 'RUNNING'
        Assert-Equal $result.data.B 'OFF'
    }
    Invoke-ProfileCase 'Control.ps1' 'ps.control.refresh-dispatch' {
        $result = @{ data = $null }
        $MediaPath = Join-Path $identity.DirectoryName 'stub.mkv'
        $SubtitlePath = @(Join-Path $identity.DirectoryName 'stub.en.srt')
        $LibraryId = 'stub-library'
        function Add-LibraryRefresh($Video, $Tracks, $Group) {
            Assert-Equal $Video $MediaPath
            Assert-Sequence $Tracks $SubtitlePath
            Assert-Equal $Group $LibraryId
            return @{ queued = 1 }
        }
        & (Get-ControlClause 'enqueue-refresh')
        Assert-Equal $result.data.queued 1
    }

    Invoke-ProfileCase 'Workbench.ps1' 'ps.workbench.cold-start-sequence' { Test-WorkbenchStart $false $false }
    Invoke-ProfileCase 'Workbench.ps1' 'ps.workbench.running-avdb-sequence' { Test-WorkbenchStart $true $false }
    Invoke-ProfileCase 'Workbench.ps1' 'ps.workbench.compose-failure-boundary' { Test-WorkbenchStart $false $true }

    Invoke-ProfileCase 'Recovery.ps1' 'ps.recovery.folder-dispatch' {
        $Provider = 'local'
        $Recovery = 'folder'
        $TaskHash = 'a' * 40
        $TaskKey = "$TaskHash-1"
        $LibraryId = '42'
        $ExpectedHash = 'e' * 64
        $MediaPath = Join-Path $identity.DirectoryName 'stub.mkv'
        $stateRoot = $identity.DirectoryName
        $runtimeRoot = $runtime.FullName
        $lock = [IO.MemoryStream]::new()
        function Read-State($Path) {
            if ($Path -ceq (Join-Path $stateRoot 'download-intake-config.json')) { return @{ ignoreHashes = @() } }
            Assert-Equal $Path (Join-Path $stateRoot 'task-history.json')
            return @{}
        }
        function Enter-ProjectLock($Name, $Seconds) {
            Assert-Equal $Name 'manual-film-recovery'
            Assert-Equal $Seconds 3
            return $lock
        }
        function Get-Command($Name) {
            Assert-Equal $Name 'python.exe'
            return @{ Source = 'stub-python' }
        }
        function Invoke-Native($File, $Arguments, $Seconds) {
            Assert-Equal $File 'stub-python'
            Assert-Sequence $Arguments @('-B', (Join-Path $runtime.FullName 'manual_recovery.py'),
                'folder', $Provider, $TaskHash, $TaskKey, $LibraryId, $MediaPath, $ExpectedHash)
            Assert-Equal $Seconds 3600
            return '{"message":"stub folder response"}'
        }
        Assert-Equal (Invoke-FilmRecovery) 'stub folder response'
        Assert-Equal $lock.CanRead $false
    }
    Invoke-ProfileCase 'Recovery.ps1' 'ps.recovery.invalid-key-boundary' {
        $Recovery = 'folder'
        $TaskHash = 'a' * 40
        $TaskKey = ('b' * 40) + '-1'
        $LibraryId = '42'
        function Read-State { throw 'invalid identity attempted to access state' }
        function Enter-ProjectLock { throw 'invalid identity attempted to obtain a lock' }
        function Invoke-Native { throw 'invalid identity attempted to invoke recovery' }
        Assert-Throws { Invoke-FilmRecovery } '[RECOVERY] 任务标识无效。'
    }

    Invoke-ProfileCase 'Intake.ps1' 'ps.intake.completion-proof-boundary' {
        $probe = @{ source = 'stub-record'; reconciled = 0; thunder = 0 }
        function Get-ReconciledVideos($Key) {
            Assert-Equal $Key 'stub-key'
            $probe.reconciled++
            return @{ source = $probe.source; size = 17 }
        }
        function Get-ThunderVideos($Key) {
            Assert-Equal $Key 'stub-key'
            $probe.thunder++
            return @{ source = $probe.source; size = 17 }
        }
        $record = @{ provider = 'local-file'; key = 'stub-key'; source = $probe.source; size = 17 }
        Assert-Equal (Confirm-IntakeCompletion $record) $true
        $record.provider = 'native-thunder'
        $record.source = 'other-record'
        Assert-Equal (Confirm-IntakeCompletion $record) $false
        $record.provider = 'thunder'
        $record.source = $probe.source
        Assert-Equal (Confirm-IntakeCompletion $record) $true
        $record.size = 18
        Assert-Equal (Confirm-IntakeCompletion $record) $false
        $record.provider = 'archived'
        Assert-Equal (Confirm-IntakeCompletion $record) $false
        Assert-Equal $probe.reconciled 2
        Assert-Equal $probe.thunder 2
    }

    Invoke-ProfileCase 'Library.ps1' 'ps.library.deferred-refresh-boundary' {
        $video = Join-Path $identity.DirectoryName 'stub.mkv'
        $subtitle = Join-Path $identity.DirectoryName 'stub.en.srt'
        $stateFile = Join-Path $identity.DirectoryName 'stub-queue.json'
        $lock = [IO.MemoryStream]::new()
        $probe = @{ saved = $null }
        function Assert-PublishedFile($Path) {
            if ($Path -cnotin @($video, $subtitle)) { throw "Unexpected input to published-file validation: $Path" }
            return $Path
        }
        function Read-State($Path) { Assert-Equal $Path $stateFile }
        function Enter-ProjectLock($Name, $Seconds) {
            Assert-Equal $Name 'library'
            Assert-Equal $Seconds 5
            return $lock
        }
        function Save-State($Path, $Value) {
            Assert-Equal $Path $stateFile
            $probe.saved = $Value
        }
        function Write-Log($Component, $Message) { Assert-Equal $Component 'Library' }
        function Get-EmbyIdentity { throw 'deferred queue attempted to query Emby' }
        function Invoke-LibraryRefresh { throw 'deferred queue attempted to refresh Emby' }
        $result = Add-LibraryRefresh $video @($subtitle, $subtitle) 'library-a' $true 'Stub title'
        Assert-Equal $result.queued 1
        Assert-Equal $result.method 'persistent queue'
        Assert-Equal $lock.CanRead $false
        Assert-Equal $probe.saved.library_refresh_pending $true
        Assert-Equal $probe.saved.entries.Count 1
        Assert-Equal $probe.saved.entries[0].path $video
        Assert-Equal $probe.saved.entries[0].library 'library-a'
        Assert-Equal $probe.saved.entries[0].expectedTitle 'Stub title'
        Assert-Sequence $probe.saved.entries[0].subtitles @($subtitle)
    }
    Invoke-ProfileCase 'Library.ps1' 'ps.library.invalid-library-boundary' {
        $video = Join-Path $identity.DirectoryName 'stub.mkv'
        function Assert-PublishedFile($Path) { Assert-Equal $Path $video; return $Path }
        function Enter-ProjectLock { throw 'invalid library attempted to obtain a lock' }
        function Save-State { throw 'invalid library attempted to write queue' }
        function Get-EmbyIdentity { throw 'invalid library attempted to query Emby' }
        Assert-Throws { Add-LibraryRefresh $video @() '../wrong-library' } '[LIBRARY] 媒体库 ID 无效。'
    }

    Invoke-ProfileCase 'Thunder.ps1' 'ps.thunder.start-adapter-boundary' {
        $scratch = Join-Path $identity.DirectoryName ('ps-fixture-' + [guid]::NewGuid().ToString('N'))
        $bridgeDir = Join-Path $scratch 'thunder'
        $fixturePath = Join-Path $bridgeDir 'Lab.ps1'
        $settings = @{ thunderRoot = $scratch }
        $previousRuntimeRoot = $script:runtimeRoot
        $script:runtimeRoot = $scratch
        $fixture = @{ running = $false; events = [Collections.Generic.List[string]]::new() }
        function Test-Path($LiteralPath) {
            if ($LiteralPath -ceq (Join-Path $scratch 'Data\bridge.dpapi')) { return $true }
            Assert-Equal $LiteralPath $fixturePath
            return [IO.File]::Exists($fixturePath)
        }
        function Invoke-Ubuntu($Arguments, $Seconds) {
            Assert-Sequence $Arguments @('ip', '-4', 'route', 'get', '192.0.2.1')
            Assert-Equal $Seconds 8
            $fixture.events.Add('Route')
            return '192.0.2.1 dev stub src 192.0.2.2'
        }
        try {
            [void][IO.Directory]::CreateDirectory($bridgeDir)
            [IO.File]::WriteAllText($fixturePath, @'
param([string]$Action, [switch]$Production, [string]$AdapterAddress, [string]$AdapterPeer)
if (!$Production) { throw 'missing Production flag in bridge dispatch' }
$fixture.events.Add("$Action|$AdapterAddress|$AdapterPeer")
switch ($Action) {
    'Configure' { return }
    'Start' { $fixture.running = $true; return }
    'Status' { return @{ running = $fixture.running; online = $fixture.running; tasks = @() } | ConvertTo-Json -Compress }
    default { throw "unexpected bridge dispatch: $Action" }
}
'@)
            Start-Thunder '192.0.2.1' $true
            Assert-Sequence $fixture.events @('Configure|192.0.2.1|', 'Status||', 'Route', 'Start|192.0.2.1|192.0.2.2', 'Status||')
        } finally {
            $script:runtimeRoot = $previousRuntimeRoot
            [IO.File]::Delete($fixturePath)
            if ([IO.Directory]::Exists($bridgeDir)) { [IO.Directory]::Delete($bridgeDir) }
            if ([IO.Directory]::Exists($scratch)) { [IO.Directory]::Delete($scratch) }
        }
    }
    Invoke-ProfileCase 'Thunder.ps1' 'ps.thunder.unconfigured-status' {
        $settings = @{ thunderRoot = '' }
        $previousRuntimeRoot = $script:runtimeRoot
        $script:runtimeRoot = $identity.DirectoryName
        try {
            function Test-Path { throw 'unconfigured bridge attempted to inspect its launcher' }
            $status = Get-ThunderStatus
            Assert-Equal $status.running $false
            Assert-Equal $status.online $false
            Assert-Equal $status.tasks.Count 0
        } finally {
            $script:runtimeRoot = $previousRuntimeRoot
        }
    }
} finally {
    $report = [ordered]@{ caseCount = $cases.Count; cases = @($cases.ToArray()); targets = @($targets.Values) }
    [IO.File]::WriteAllText($identity.FullName, (ConvertTo-Json -InputObject $report -Depth 8))
}
if (!$cases.Count -or @($cases | Where-Object { !$_.passed }).Count) { exit 1 }
