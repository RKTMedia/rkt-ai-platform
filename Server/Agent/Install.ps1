[CmdletBinding()]
param([string]$Python)
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'Resolve-Python.ps1')
$py=Get-RktPython $Python
$venv=Join-Path $PSScriptRoot '.venv'
if (-not (Test-Path "$venv\Scripts\python.exe")) {
 & $py -m venv $venv
 if ($LASTEXITCODE) {throw 'Use a normal Python installation with venv support (not ComfyUI embedded Python).'}
}
& "$venv\Scripts\python.exe" -m pip install -r "$PSScriptRoot\requirements-ui.txt"
if ($LASTEXITCODE) {throw 'UI dependency installation failed; base CLI works without them.'}
Write-Host 'RKT Agent CLI installed. Run Start-RktAgent.cmd.'
