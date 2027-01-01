param([Parameter(Mandatory=$true)][ValidateSet('Client','Server','Agent')][string]$Component,[Parameter(Mandatory=$true)][string]$Target,[string]$Python='python.exe',[switch]$Plan)
$ErrorActionPreference='Stop'
$argsList=@((Join-Path $PSScriptRoot 'update_platform.py'),'--component',$Component,'--target',$Target)
if(!$Plan){$argsList+='--apply'}
& $Python @argsList
exit $LASTEXITCODE
