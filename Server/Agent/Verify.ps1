[CmdletBinding()]
param([string]$Python,[switch]$Live)
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'Resolve-Python.ps1')
$py=Get-RktPython $Python
Push-Location $PSScriptRoot
try {
 & $py -X utf8 -m unittest discover -s tests -v
 if ($LASTEXITCODE) {throw 'Tests failed'}
 if ($Live) {
  & $py -X utf8 -m rkt_agent --doctor
  if ($LASTEXITCODE) {throw 'Live diagnostics: missing configuration or service'}
 }
} finally {Pop-Location}
