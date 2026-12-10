#Requires -Version 7.4
param([Parameter(Mandatory)][string]$TestDirectory)
$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
[void][IO.Directory]::CreateDirectory($TestDirectory)
$checks = [Collections.Generic.List[string]]::new()

function Assert-Scenario($Condition, [string]$Name) {
    if (!$Condition) { throw "Scenario failed: $Name" }
    $checks.Add($Name)
}

& {
    . (Join-Path $here '..\runtime\Control.ps1') -Library
    function Start-ProjectWsl {}
    function Get-WslGateway {'172.26.176.1'}
    function Invoke-Ubuntu { Fail '[DOCKER] isolated Engine unavailable' }
    $caught = try { Start-Workbench; '' } catch { Get-SafeError $_ }
    Assert-Scenario ($caught -match 'DOCKER') 'Docker startup failure surfaced before applications start'
    function Invoke-Ubuntu {}
    function Get-DockerState {'active'}
    function Invoke-Compose { Fail '[TEST] isolated invalid Compose' }
    $caught = try { Start-Workbench; '' } catch { Get-SafeError $_ }
    Assert-Scenario ($caught -match 'AVDB.*Compose') 'AVdb startup failure names configuration and preserves existing deployment'
}

& {
    . (Join-Path $here '..\runtime\Control.ps1') -Library
    $id = 'a' * 64
    function Invoke-Ubuntu([string[]]$Arguments) {
        if ($Arguments[1] -eq 'ps') { return $id }
        return '/avbd-avdb-1|running|healthy|unrelated|avdb|/mnt/d/Applications/AVdb/compose.yaml|/mnt/d/DockerData/AVdb/data:bind'
    }
    $caught = try { [void](Get-AvdbContainer); '' } catch { Get-SafeError $_ }
    Assert-Scenario ($caught -like '*保留该容器*') 'A same-named Docker container with nonproject ownership is rejected'
    function Invoke-Ubuntu([string[]]$Arguments) {
        if ($Arguments[1] -eq 'ps') { return $id }
        if ($Arguments[-1] -ne $id) { throw 'Expected the immutable container ID' }
        return '/avbd-avdb-1|running|healthy|avbd|avdb|/mnt/d/Applications/AVdb/compose.yaml|/mnt/d/DockerData/AVdb/data:bind'
    }
    $actual = Get-AvdbContainer
    Assert-Scenario ($actual.healthy -and $actual.id -eq $id) 'The nominated container requires matching ownership, mount and immutable ID'
    function Get-WslRunning { $true }
    function Get-WorkbenchWsl { Fail '[WSL] fixture path mismatch' }
    function Get-DockerState { throw 'Docker was reached before distro verification' }
    $caught = try { Stop-Avdb; '' } catch { Get-SafeError $_ }
    Assert-Scenario ($caught -eq '[WSL] fixture path mismatch') 'A replacement distro with the same name is rejected before Docker or WSL mutations'
}

& {
    . (Join-Path $here '..\runtime\Control.ps1') -Library
    function Get-WslRunning {$true}
    function Get-WorkbenchWsl {}
    function Get-DockerState {'active'}
    function Get-AvdbContainer {@{running=$false}}
    function Read-State {@{released=$false}}
    function Assert-WslDedicated {Fail '[SHARED] External session or container'}
    function Invoke-Ubuntu {throw 'Unexpected shared service shutdown'}
    function Invoke-Native {throw 'Unexpected distribution termination'}
    $reasons=[Collections.Generic.List[string]]::new()
    function Release-SharedWorkbench([string]$Reason) {$reasons.Add($Reason)}
    Stop-WorkbenchInfrastructure
    Assert-Scenario ($reasons.Count -eq 1) 'Shared Ubuntu/Docker follow the existing project-only lease release'
}

& {
    . (Join-Path $here '..\runtime\Control.ps1') -Library
    $script:stopFailures=[ordered]@{}
    $seen=[Collections.Generic.List[string]]::new()
    function Write-Log {}
    function Stop-WorkbenchStep([string]$Component) {
        $seen.Add($Component)
        if ($Component -eq '迅雷桥接') { Fail '[THUNDER] HTTP 503' }
    }
    $reason=try { Stop-Workbench; '' } catch { Get-SafeError $_ }
    Assert-Scenario ($reason -match '迅雷桥接.*503' -and $seen.Contains('WSL/Docker')) 'A bridge failure preserves its reason and still releases independent services'
}

& {
    . (Join-Path $here '..\runtime\Control.ps1') -Library
    $stateRoot=$TestDirectory
    $stateLog=$TestDirectory
    $seen=[Collections.Generic.List[string]]::new()
    function Stop-WorkbenchStep([string]$Component) { $seen.Add($Component) }
    $script:stopFailures=[ordered]@{'迅雷桥接'='[THUNDER] HTTP 503';'Amane'='[AMANE] busy'}
    Set-ModeEvent 'A' 'STOP_FAILED' (Format-StopFailures $script:stopFailures)
    $StopComponent='迅雷桥接'
    $null=try { Invoke-ModeOperation 'A' $false } catch { Get-SafeError $_ }
    $event=Get-ModeEvent 'A'
    Assert-Scenario (($seen -join ',') -eq '迅雷桥接' -and $event.failedComponents.Count -eq 1 -and $event.failedComponents.Contains('Amane')) 'Selective retry stops only the chosen failed component and retains other errors'
}

& {
    . (Join-Path $here '..\runtime\Control.ps1') -Library
    $stateRoot = $TestDirectory
    $stateLog = $TestDirectory
    $settings.confirmationSeconds = 1
    $settings.exitSeconds = 1
    $script:operation = 'isolated-emby-timeout'
    function Get-DesktopOwners { return @{ emby=@(@{ ProcessId=$PID }) } }
    function Get-EmbyService { return $null }
    function Get-EmbyIdentity { return $null }
    function Write-Log {}
    $caught = try { Stop-Viewing; '' } catch { Get-SafeError $_ }
    $entry = Read-State (Join-Path $stateRoot 'mode-B.json')
    Assert-Scenario ($caught -like '*超过*' -and $entry.state -eq 'WAITING_FOR_USER_CONFIRMATION' -and (Get-Process -Id $PID)) 'Unresponsive Emby enters WAITING_FOR_USER_CONFIRMATION and times out without ending process'
    $script:operation = 'isolated-emby-cancel'
    Save-State (Join-Path $stateRoot 'cancel-B.json') @{operation=$script:operation}
    $caught = try { Stop-Viewing; '' } catch { Get-SafeError $_ }
    Assert-Scenario ($caught -like '*用户取消*') 'Explicit confirmation cancellation ends the wait safely'
    function Get-Listener { return @{ OwningProcess=$PID } }
    function Get-EmbyIdentity { $settings.embyServerId }
    function Request-Emby { return @{ StatusCode=204 } }
    function Get-ExactProcess {}
    $caught = try { Stop-Viewing; '' } catch { Get-SafeError $_ }
    Assert-Scenario ($caught -match 'TIMEOUT.*Emby.*8096') 'Emby HTTP 204 alone cannot pass stop verification'
}

& {
    . (Join-Path $here '..\runtime\Control.ps1') -Library
    $stateRoot = $TestDirectory
    $eventPath = Join-Path $stateRoot 'mode-A.json'
    Save-State $eventPath @{ state='STARTING'; owner=$PID; ownerStart=0; operation='stale' }
    Assert-Scenario ($null -eq (Get-ModeEvent 'A')) 'An abandoned transition with a reused PID cannot mask live checks after reacquisition'
    Save-State $eventPath @{ state='STARTING'; owner=$PID; ownerStart=(Get-Process -Id $PID).StartTime.ToUniversalTime().Ticks; operation='active' }
    Assert-Scenario ((Get-ModeEvent 'A').operation -eq 'active') 'A matching live transition remains visible across controller processes'
}

& {
    . (Join-Path $here '..\runtime\Control.ps1') -Library
    $stateRoot = $TestDirectory
    $stateLog = $TestDirectory
    $stateFile = Join-Path $TestDirectory 'isolated-refresh.json'
    $script:operation='isolated-refresh-failure'
    $entry=@{id='old';path='fixture.mp4';subtitles=@()}
    Save-State $stateFile @{library_refresh_pending=$true;entries=@($entry)}
    function Get-EmbyIdentity { $settings.embyServerId }
    function Assert-PublishedFile($Path) { $Path }
    function Request-Emby { @{ StatusCode=500 } }
    $check = Invoke-LibraryRefresh
    Assert-Scenario ($check.library_refresh_pending -and $check.error -like '*500*') 'Emby scan failure preserves queued files and the error'
    function Request-Emby { @{ StatusCode=204 } }
    function Confirm-LibraryEntries($Entries) {
        $new=@{id='new';path='fixture.mp4';subtitles=@()}
        Save-State $stateFile @{library_refresh_pending=$true;entries=@($new)}
        @{entry='old';item=17}
    }
    $check = Invoke-LibraryRefresh
    Assert-Scenario ($check.library_refresh_pending -and $check.confirmed -eq 1 -and (Read-State $stateFile).entries.id -eq 'new') 'An older scan cannot clear a newer publication of the same path'
    $stale = @{id='stale';path='missing.mp4';subtitles=@()}
    $valid = @{id='valid';path='ready.mp4';subtitles=@()}
    Save-State $stateFile @{library_refresh_pending=$true;entries=@($stale,$valid)}
    function Assert-PublishedFile($Path) { if ($Path -eq 'missing.mp4') { Fail '[LIBRARY] Missing fixture' }; return $Path }
    function Confirm-LibraryEntries($Entries) {
        if (@($Entries).Count -ne 1 -or $Entries[0].id -ne 'valid') { throw 'Invalid entry was sent to verification' }
        @{entry='valid';item=18}
    }
    $check = Invoke-LibraryRefresh
    Assert-Scenario ($check.confirmed -eq 1 -and $check.library_refresh_pending -and $check.error -like '*1 项*' -and
        (Read-State $stateFile).entries.id -eq 'stale') 'A missing queued file does not block valid films and is retained for review'
}

[ordered]@{ success=$true; checks=@($checks) } | ConvertTo-Json -Depth 6
