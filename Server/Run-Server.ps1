# Foreground process for Task Scheduler (no GUI or detached child process).
$ErrorActionPreference='Stop'
Set-Location -LiteralPath $PSScriptRoot
$py=Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if(!(Test-Path -LiteralPath $py)){throw 'Run Install.ps1 first'}
# Preserve Python exit code for Task Scheduler failure restart; do not terminate healthy jobs.
$ErrorActionPreference='Continue'
& $py -u -m rkt_control.service >> (Join-Path $PSScriptRoot 'runtime\service.out.log') 2>> (Join-Path $PSScriptRoot 'runtime\service.err.log')
exit $LASTEXITCODE
