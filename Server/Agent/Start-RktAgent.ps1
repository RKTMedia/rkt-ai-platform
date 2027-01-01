[CmdletBinding()]
param([ValidateSet('professional','quality','fast')][string]$Mode,
[string]$Project,[string]$Session,[string]$Task,[string]$TaskFile,[string]$Model,
[int]$MaxSteps,[int]$NumCtx,[ValidateSet('readonly','confirm','workspace','full')][string]$Permissions='workspace',
[switch]$Resume,[switch]$Doctor,[string]$Config,[switch]$Version)
$ErrorActionPreference='Stop'
$env:PYTHONIOENCODING='utf-8'; $env:PYTHONUTF8='1'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
. (Join-Path $PSScriptRoot 'Resolve-Python.ps1')
$py=Get-RktPython
$tempTask=$null
if ($Task -and -not $TaskFile) {
  $tempTask=Join-Path ([IO.Path]::GetTempPath()) ('rkt-task-'+[guid]::NewGuid().ToString('N')+'.txt')
  [IO.File]::WriteAllText($tempTask,$Task,[Text.UTF8Encoding]::new($false))
  $TaskFile=$tempTask; $Task=$null
}
$cli=@('-X','utf8',(Join-Path $PSScriptRoot 'rktagent.py'),'--permissions',$Permissions)
foreach ($kv in @{mode=$Mode;project=$Project;session=$Session;task=$Task;'task-file'=$TaskFile;model=$Model;'max-steps'=$MaxSteps;'num-ctx'=$NumCtx;config=$Config}.GetEnumerator()) {
 if ($kv.Value) { $cli+=@('--'+$kv.Key,[string]$kv.Value) }
}
if ($Resume) {$cli+='--resume'}; if ($Doctor) {$cli+='--doctor'}; if ($Version) {$cli+='--version'}
try { & $py @cli; $code=$LASTEXITCODE } catch { Write-Error $_; $code=1 } finally { if ($tempTask) { Remove-Item -LiteralPath $tempTask -Force -ErrorAction SilentlyContinue } }
exit $code
