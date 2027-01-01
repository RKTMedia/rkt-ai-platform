param([string]$Python='python.exe',[switch]$Disable)
$ErrorActionPreference='Stop'
$Name='RKT-AI-ProfessionalScheduler-Client'
if($Disable){Stop-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue;Unregister-ScheduledTask -TaskName $Name -Confirm:$false -ErrorAction SilentlyContinue;return}
$exe=(Get-Command $Python).Source
$action=New-ScheduledTaskAction -Execute $exe -Argument '-m rkt_client.pro_admin worker' -WorkingDirectory $PSScriptRoot
$user=[System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$trigger=New-ScheduledTaskTrigger -AtLogOn -User $user
$settings=New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $Name -Action $action -Trigger $trigger -Settings $settings -User $user -RunLevel Limited -Force | Out-Null
Start-ScheduledTask -TaskName $Name
