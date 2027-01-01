# Dot-source this helper; no installs or service mutations.
function Get-RktPython {
 param([string]$Explicit)
 foreach ($candidate in @($Explicit,$env:RKT_AGENT_PYTHON,(Join-Path $PSScriptRoot '.venv\Scripts\python.exe'))) {
   if ($candidate) { $cmd=Get-Command $candidate -ErrorAction SilentlyContinue; if ($cmd) { return $cmd.Source }; if (Test-Path -LiteralPath $candidate) { return $candidate } }
 }
 $cmd=Get-Command python.exe -ErrorAction SilentlyContinue
 if ($cmd) { return $cmd.Source }
 throw 'Python not found. Run Install.ps1 with -Python or set RKT_AGENT_PYTHON.'
}
