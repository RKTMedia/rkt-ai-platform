# Run under the same Windows account as the configured client (elevated for task registration).
param([Parameter(Mandatory=$true)][PSCredential]$Credential)
$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (!(Test-Path $python)) { $python = (Get-Command python.exe -ErrorAction Stop).Source }
$action = New-ScheduledTaskAction -Execute $python -Argument '-m rkt_client.headless' -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -AtStartup
$options = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew -StartWhenAvailable
Register-ScheduledTask -TaskName 'RKT AI Headless' -Action $action -Trigger $trigger -Settings $options -User $Credential.UserName -Password $Credential.GetNetworkCredential().Password -Force
Start-ScheduledTask -TaskName 'RKT AI Headless'
