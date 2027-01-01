[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$ExpectedHost,
    [Parameter(Mandatory=$true)][string]$PlatformRoot,
    [Parameter(Mandatory=$true)][string]$ReleaseRoot,
    [switch]$Apply
)
$ErrorActionPreference='Stop'
if ($env:COMPUTERNAME -ine $ExpectedHost) { throw 'Unexpected execution host' }
$root=(Resolve-Path -LiteralPath $PlatformRoot).Path
$release=(Resolve-Path -LiteralPath $ReleaseRoot).Path
$config=Get-Content -LiteralPath (Join-Path $root 'config.json') -Raw | ConvertFrom-Json
$agent=(Resolve-Path -LiteralPath $config.agent_root).Path
$python=Join-Path $root '.venv\Scripts\python.exe'
$updater=Join-Path $release 'update_platform.py'
$console=Join-Path $release 'Server\compute_console.py'
if (!(Test-Path -LiteralPath $updater -PathType Leaf)) { throw 'Release updater is missing' }
if (!(Test-Path -LiteralPath $console -PathType Leaf)) { throw 'Release compute console is missing' }
$serviceTask=Get-ScheduledTask -TaskName 'RKT-AI-Server' -TaskPath '\'
if ($serviceTask.Actions.Count -ne 1 -or $serviceTask.Actions[0].WorkingDirectory.TrimEnd('\') -ine $root.TrimEnd('\')) {
    throw 'Scheduled task is bound to another installation'
}

function Get-Plan([string]$component,[string]$target,[switch]$WriteChanges) {
    $argsList=@($updater,'--component',$component,'--target',$target)
    if ($WriteChanges) { $argsList+='--apply' }
    $raw=& $python @argsList
    if ($LASTEXITCODE -ne 0) { throw "$component update failed: $($raw -join ' ')" }
    $raw | ConvertFrom-Json
}
function Invoke-Status([string]$operation) {
    $raw=& $python $console $root $operation
    if ($LASTEXITCODE -ne 0) { throw "Local API failed: $operation" }
    $raw | ConvertFrom-Json
}
function Test-ComputeStopped {
    $task=Get-ScheduledTask -TaskName 'RKT-AI-Server' -TaskPath '\' -ErrorAction Stop
    if ($task.State -ne 'Ready') { return $false }
    # The task wrapper may have exited before the Python service.
    $processes=Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction Stop
    foreach ($process in $processes) {
        if ($process.CommandLine -match '(?:^|\s)-m\s+rkt_control\.service(?:\s|$)') { return $false }
    }
    return $true
}
function Wait-ComputeStopped {
    $deadline=(Get-Date).AddSeconds(60)
    do {
        if (Test-ComputeStopped) { return }
        Start-Sleep -Milliseconds 500
    } while ((Get-Date) -lt $deadline)
    throw 'Unable to confirm task and service shutdown; no live source overwrite'
}
function Start-ExistingTask {
    Start-ScheduledTask -TaskName 'RKT-AI-Server' -TaskPath '\'
    $deadline=(Get-Date).AddSeconds(90)
    do {
        try { $state=Invoke-Status 'status'; if($state.backend_ok) { return $state } } catch {}
        Start-Sleep -Seconds 2
        if ((Get-Date) -ge $deadline) { throw 'Main backend did not reach readiness' }
    } while ($true)
}
function Stop-ExistingTask {
    Invoke-Status 'drain' | Out-Null
    $deadline=(Get-Date).AddMinutes(10)
    do {
        $state=(Invoke-Status 'status').lifecycle
        if (!$state) { throw 'Server did not return drain state' }
        if ($state.active_jobs -eq 0 -and $state.direct_requests -eq 0) { break }
        if ((Get-Date) -ge $deadline) { throw 'Timed out waiting for active work; no files replaced' }
        Start-Sleep -Seconds 2
    } while ($true)
    $reviewer=Invoke-Status 'supervisor'
    if($reviewer.resident){Invoke-Status 'classifier-stop' | Out-Null}
    Invoke-Status 'shutdown' | Out-Null
    Wait-ComputeStopped
}

$plans=@(
    (Get-Plan 'Server' $root),
    (Get-Plan 'Agent' $agent)
)
if (!$Apply) {
    $plans | ForEach-Object { [pscustomobject]@{Component=$_.component;Target=$_.target;Changes=@($_.changed).Count} }
    Invoke-Status 'status'
    Invoke-Status 'supervisor'
    return
}

$backup=Join-Path $release 'rollback'
if (Test-Path -LiteralPath $backup) { throw 'A rollback already exists for this release directory' }
$files=@()
foreach ($plan in $plans) {
    foreach ($relative in $plan.changed) {
        $path=Join-Path $plan.target $relative
        $old=Join-Path (Join-Path $backup $plan.component) $relative
        $exists=Test-Path -LiteralPath $path -PathType Leaf
        if ($exists) {
            $null=New-Item -ItemType Directory -Force -Path (Split-Path -Parent $old)
            Copy-Item -LiteralPath $path -Destination $old
        }
        $hash=if ($exists) { (Get-FileHash -LiteralPath $path).Hash } else { $null }
        if ($exists -and (Get-FileHash -LiteralPath $old).Hash -ne $hash) { throw 'Source changed during backup' }
        $files+=[pscustomobject]@{Target=$path;Backup=$old;Existed=$exists;Hash=$hash}
    }
}
$null=New-Item -ItemType Directory -Force -Path $backup
ConvertTo-Json -InputObject $files -Depth 4 | Set-Content -LiteralPath (Join-Path $backup 'files.json') -Encoding UTF8
$before=Invoke-Status 'supervisor'
$classifier=$before
$updated=$false
try {
    Stop-ExistingTask
    if (!(Test-ComputeStopped)) { throw "Service restarted before maintenance" }
    foreach ($file in $files) {
        $current=if (Test-Path -LiteralPath $file.Target -PathType Leaf) { (Get-FileHash -LiteralPath $file.Target).Hash } else { $null }
        if ($current -ne $file.Hash) { throw 'Local change after planning; new plan required' }
    }
    $updated=$true
    Get-Plan 'Server' $root -WriteChanges | Out-Null
    Get-Plan 'Agent' $agent -WriteChanges | Out-Null
    Push-Location -LiteralPath $root
    try {
        & $python -c "import rkt_control.service; from rkt_control import __version__; print('Server import:',__version__)"
        if ($LASTEXITCODE -ne 0) { throw 'Updated server failed import' }
        & $python -c "import sys; sys.path.insert(0,sys.argv[1]); import rkt_agent.engine; print('Agent import OK')" $agent
        if ($LASTEXITCODE -ne 0) { throw 'Updated Agent failed import' }
    } finally { Pop-Location }
    $live=Start-ExistingTask
    if (!$live.backend_ok) { throw 'Main backend did not report healthy after restart' }
    $classifier=Invoke-Status 'supervisor'
    if ([bool]$classifier.enabled -ne [bool]$before.enabled) { throw 'Supervisor policy changed during update' }
    if ($before.enabled -and $before.resident) {
        Invoke-Status 'classifier-start' | Out-Null
        $deadline=(Get-Date).AddSeconds(180)
        do {
            $classifier=Invoke-Status 'supervisor'
            if ($classifier.ready) { break }
            if ((Get-Date) -ge $deadline) { throw 'Supervisor did not reach readiness' }
            Start-Sleep -Seconds 3
        } while ($true)
    }
    $probe=Invoke-Status 'agent-smoke'
    if (!$probe.answer_verified -or !$probe.backend_ok) { throw 'Agent did not confirm the end-to-end probe' }
    [pscustomobject]@{
        AgentVerified=$true
        Host=$env:COMPUTERNAME;Platform=$root;Agent=$agent;
        ServerVersion=(Get-Content -LiteralPath (Join-Path $root 'VERSION') -Raw).Trim();
        AgentVersion=(Get-Content -LiteralPath (Join-Path $agent 'VERSION') -Raw).Trim();
        MainBackendHealthy=$live.backend_ok;SupervisorReady=[bool]$classifier.ready;
        Rollback=$backup
    }
} catch {
    $failure=$_
    if ($updated) {
        if (!(Test-ComputeStopped)) {
            Stop-ExistingTask
        }
        Wait-ComputeStopped
        foreach ($plan in $plans) {
            if (Test-Path -LiteralPath (Join-Path $plan.target '.rkt-transaction')) {
                & $python $updater --component $plan.component --target $plan.target --recover | Out-Null
                if ($LASTEXITCODE -ne 0) { throw 'Unfinished source transaction; keep the service stopped' }
            }
        }
        foreach ($file in $files) {
            if ($file.Existed -and (Get-FileHash -LiteralPath $file.Backup).Hash -ne $file.Hash) {
                throw 'Rollback data failed integrity check'
            }
        }
        foreach ($file in $files) {
            if ($file.Existed) { Copy-Item -LiteralPath $file.Backup -Destination $file.Target -Force }
            elseif (Test-Path -LiteralPath $file.Target -PathType Leaf) { Remove-Item -LiteralPath $file.Target }
        }
        foreach ($file in $files) {
            $actual=if (Test-Path -LiteralPath $file.Target -PathType Leaf) { (Get-FileHash -LiteralPath $file.Target).Hash } else { $null }
            if ($actual -ne $file.Hash) { throw 'Rollback verification failed; service remains stopped' }
        }
        Start-ExistingTask | Out-Null
        if ($before.enabled -and $before.resident) { Invoke-Status 'classifier-start' | Out-Null }
    } else {
        try {
            if (Test-ComputeStopped) { Start-ExistingTask | Out-Null }
            else { Invoke-Status 'undrain' | Out-Null }
            if ($before.enabled -and $before.resident) { Invoke-Status 'classifier-start' | Out-Null }
        } catch { Write-Warning $_ }
    }
    throw $failure
}
