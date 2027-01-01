param([bool]$Enabled=$true)
$ErrorActionPreference='Stop'
# Start under the same Windows account, no elevation or password persistence.
$name='RKT-AI-Control-Center'
if (!$Enabled) { Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue; return }
$me=[System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$arg='-NoProfile -WindowStyle Hidden -File "'+(Join-Path $PSScriptRoot 'Start-Control.ps1')+'"'
$action=New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $arg -WorkingDirectory $PSScriptRoot
$trigger=New-ScheduledTaskTrigger -AtLogOn -User $me
$principal=New-ScheduledTaskPrincipal -UserId $me -LogonType Interactive -RunLevel Limited
$settings=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
