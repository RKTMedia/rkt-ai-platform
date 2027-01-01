# Read-only readiness diagnostics; does not launch jobs or modify GPU residency.
$ErrorActionPreference='Stop'
Set-Location -LiteralPath $PSScriptRoot
$py=Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (!(Test-Path -LiteralPath $py)) { throw 'Run Install.ps1 first' }
& $py -m rkt_control.preflight
if ($LASTEXITCODE -ne 0) { throw 'Readiness diagnostic failed' }
Get-ScheduledTask -TaskName 'RKT-AI-Server','RKT-AI-Control-Center' -ErrorAction SilentlyContinue | Select-Object TaskName,State
