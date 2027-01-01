# Install one at-startup task. Same user as installation so ACLs and existing workers remain usable.
# Task Scheduler stores the Windows logon credential; no password is written to app config.
param([switch]$Disable,[System.Management.Automation.PSCredential]$Credential)
$ErrorActionPreference='Stop'
$name='RKT-AI-Server'
if($Disable){Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue; return}
$me=[System.Security.Principal.WindowsIdentity]::GetCurrent().Name
if(!$Credential){$Credential=Get-Credential -UserName $me -Message 'Same Windows account used to install RKT AI Server. Required for unattended startup.'}
if(!$Credential){throw 'Credential not supplied; use normal logon autostart or run manually.'}
if($Credential.UserName -ne $me){throw "Use the installation account $me. A dedicated service account needs explicit filesystem/worker configuration."}
$action=New-ScheduledTaskAction -Execute 'powershell.exe' -Argument ('-NoProfile -NonInteractive -WindowStyle Hidden -File "'+(Join-Path $PSScriptRoot 'Run-Server.ps1')+'"') -WorkingDirectory $PSScriptRoot
$trigger=New-ScheduledTaskTrigger -AtStartup
$trigger.Delay='PT30S'
$settings=New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings -User $Credential.UserName -Password ($Credential.GetNetworkCredential().Password) -RunLevel Limited -Force | Out-Null
Write-Host 'Startup task registered. Start-Control.ps1 uses this task for subsequent starts. If an existing detached controller is running, drain/stop it before starting the task.'
