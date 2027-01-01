[CmdletBinding()]
param([ValidateSet('Status','Start','Drain','Undrain','Stop','Restart')][string]$Action='Status',[int]$TimeoutSeconds=600)
$ErrorActionPreference='Stop'
Set-Location -LiteralPath $PSScriptRoot
$py=Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if(!(Test-Path -LiteralPath $py)){throw 'Run Install.ps1 first'}
function Invoke-Local([string]$Route,[switch]$Post){
    $raw=& $py -c "import sys,json;from rkt_control.client import call;print(json.dumps(call(sys.argv[1],{} if sys.argv[2]=='True' else None,timeout=5)))" $Route ([string]$Post.IsPresent)
    if($LASTEXITCODE -ne 0){throw "Local API failed: $Route"}
    $raw | ConvertFrom-Json
}
function Start-Rkt {
    & (Join-Path $PSScriptRoot 'Start-Control.ps1') -ServiceOnly
}
function Test-FreeLock {
    & $py -m rkt_control.lock_probe 2>$null | Out-Null
    return ($LASTEXITCODE -eq 0)
}
function Stop-Rkt {
    if (Test-FreeLock) { return }
    Invoke-Local '/v1/service/drain' -Post | Out-Null
    $deadline=(Get-Date).AddSeconds($TimeoutSeconds)
    do {
        $status=Invoke-Local '/v1/status'
        if($status.lifecycle.active_jobs -eq 0 -and $status.lifecycle.direct_requests -eq 0){break}
        if((Get-Date) -ge $deadline){throw 'Drain timeout; active work was not killed. Service remains drained. Use Undrain or retry Stop.'}
        Start-Sleep -Seconds 2
    } while($true)
    Invoke-Local '/v1/service/shutdown' -Post | Out-Null
    # Wait for the process to release its singleton lock, not merely close its HTTP listener.
    $deadline=(Get-Date).AddSeconds(30)
    do {
        if(Test-FreeLock){
            # The foreground scheduled wrapper can outlive the Python process briefly.
            $task=Get-ScheduledTask -TaskName 'RKT-AI-Server' -TaskPath '\' -ErrorAction SilentlyContinue
            if (!$task -or $task.State -ne 'Running') { return }
        }
        if((Get-Date) -ge $deadline){throw 'Service did not release its lock; no forced kill performed'}
        Start-Sleep -Milliseconds 500
    } while($true)
}
switch($Action){
    Status {if (Test-FreeLock) { [pscustomobject]@{state='stopped'} } else { Invoke-Local '/v1/status' }}
    Start {Start-Rkt}
    Drain {Invoke-Local '/v1/service/drain' -Post}
    Undrain {Invoke-Local '/v1/service/undrain' -Post}
    Stop {Stop-Rkt}
    Restart {Stop-Rkt;Start-Rkt}
}
