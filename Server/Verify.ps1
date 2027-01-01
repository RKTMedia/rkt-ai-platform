$ErrorActionPreference='Stop'
Set-Location -LiteralPath $PSScriptRoot
$py=Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (!(Test-Path -LiteralPath $py)) { throw 'Run Install.ps1 first' }
$cfg=Get-Content -LiteralPath 'config.json' -Raw | ConvertFrom-Json
$old=$env:RKT_TEST_AGENT_ROOT
$oldPath=$env:PYTHONPATH
try {
    $env:RKT_TEST_AGENT_ROOT=$cfg.agent_root
    if ($oldPath) { $env:PYTHONPATH="$($cfg.agent_root);$oldPath" }
    else { $env:PYTHONPATH=$cfg.agent_root }
    & $py -m unittest discover -s tests -v
    if ($LASTEXITCODE -ne 0) { throw 'Tests failed' }
    & $py -c "from rkt_control.client import call; import json; print(json.dumps(call('/v1/status'),ensure_ascii=False,indent=2))"
    if ($LASTEXITCODE -ne 0) { throw 'Controller API is not responding. Start it with Start-Control.ps1.' }
} finally { $env:RKT_TEST_AGENT_ROOT=$old; $env:PYTHONPATH=$oldPath }
