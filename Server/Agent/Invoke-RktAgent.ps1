[CmdletBinding()]
param([string]$Task,[string]$TaskFile,[string]$Model,[int]$MaxSteps,[int]$NumCtx,[string]$Project,[string]$Session,[ValidateSet('readonly','confirm','workspace','full')][string]$Permissions='workspace',[ValidateSet('professional','quality','fast')][string]$Mode='professional',[string]$Config,[switch]$Resume)
$ErrorActionPreference='Stop'
if (-not $Task -and -not $TaskFile -and -not $Resume) {throw 'Give -Task, -TaskFile or -Resume'}
& "$PSScriptRoot\Start-RktAgent.ps1" @PSBoundParameters
exit $LASTEXITCODE
