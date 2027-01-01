param([switch]$ServiceOnly)
$ErrorActionPreference='Stop'
Set-Location -LiteralPath $PSScriptRoot
$py=Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$pyw=Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
if (!(Test-Path -LiteralPath $py)) { throw 'Run Install.ps1 first' }
function Test-Control {
    # An expected connection failure is just a negative readiness probe. PowerShell
    # 5.1 can promote native stderr to a terminating NativeCommandError under Stop,
    # which otherwise prevents the scheduled service from ever being started.
    $previous=$ErrorActionPreference
    try {
        $ErrorActionPreference='Continue'
        & $py -c "from rkt_control.client import call; call('/v1/status',timeout=2)" 2>$null | Out-Null
        return ($LASTEXITCODE -eq 0)
    } catch { return $false }
    finally { $ErrorActionPreference=$previous }
}
if (!(Test-Control)) {
    $task=Get-ScheduledTask -TaskName 'RKT-AI-Server' -TaskPath '\' -ErrorAction SilentlyContinue
    $p=$null
    if ($task) {
        $expected=Join-Path $PSScriptRoot 'Run-Server.ps1'
        if (!$task.Actions -or @($task.Actions).Count -ne 1 -or $task.Actions[0].Arguments -notmatch [regex]::Escape(('"'+$expected+'"'))) { throw 'RKT-AI-Server belongs to a different installation; inspect Task Scheduler.' }
        if ($task.State -eq 'Disabled') { throw 'RKT-AI-Server is disabled. Enable it explicitly or remove the boot task.' }
        if ($task.State -ne 'Running') { Start-ScheduledTask -TaskName 'RKT-AI-Server' -TaskPath '\' }
    } else {
        $p=Start-Process -FilePath $py -ArgumentList '-m','rkt_control.service' -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $PSScriptRoot 'runtime\service.out.log') -RedirectStandardError (Join-Path $PSScriptRoot 'runtime\service.err.log') -PassThru
    }
    $deadline=(Get-Date).AddSeconds(60)
    do {
        if (Test-Control) { break }
        if ($p -and $p.HasExited) { throw 'Controller failed to start; inspect runtime\service.err.log' }
        Start-Sleep -Milliseconds 500
    } while ((Get-Date) -lt $deadline)
    if (!(Test-Control)) { throw 'Controller API not responding; inspect logs and local_api_url. No process was killed.' }
}
if (!$ServiceOnly) {
    if (!(Test-Path -LiteralPath $pyw)) { $pyw=$py }
    Start-Process -FilePath $pyw -ArgumentList '-m','rkt_control.gui' -WorkingDirectory $PSScriptRoot
}
