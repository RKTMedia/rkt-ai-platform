param([string]$ClientRoot='C:\Tools\RKT-AI-Client')
$ErrorActionPreference='Stop'
$root=(Resolve-Path -LiteralPath $ClientRoot).Path
$python=Join-Path $root '.venv\Scripts\pythonw.exe'
if (-not (Test-Path -LiteralPath $python)) { throw "Python client runtime not found: $python" }
$identity=[Security.Principal.WindowsIdentity]::GetCurrent()
$action=New-ScheduledTaskAction -Execute $python -Argument '-m rkt_client.checklist_worker' -WorkingDirectory $root
$logon=New-ScheduledTaskTrigger -AtLogOn -User $identity.Name
$repeat=New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 2)
$principal=New-ScheduledTaskPrincipal -UserId $identity.Name -LogonType Interactive -RunLevel Limited
$options=New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
$null=Register-ScheduledTask -TaskName 'RKT-AI-Checklist-Executor' -Action $action -Trigger @($logon,$repeat) -Principal $principal -Settings $options -Force
