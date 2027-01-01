[CmdletBinding()]
param([ValidateSet('status','profile','submit','job','cancel','pause','resume','models','metrics','model')][string]$Action='status', [string]$JobId, [ValidateSet('auto','professional','quality','fast','off')][string]$Profile='auto', [ValidateSet('image','video','none')][string]$Target='image', [switch]$NoWarm, [string]$JsonFile, [string]$Server, [string]$ControlRoot='%PROGRAMDATA%\RKT AI\ControlCenter', [switch]$Wait, [string]$IdempotencyKey, [string]$Model, [ValidateSet('load','unload')][string]$ModelAction='load')
$ErrorActionPreference='Stop'
$body=$null
if ($Action -eq 'profile') { $body=@{profile=$Profile; target=$Target; warm=(!$NoWarm)} | ConvertTo-Json -Compress }
if ($Action -eq 'submit') { if (!$JsonFile) { throw 'Specify -JsonFile' }; $body=Get-Content -LiteralPath $JsonFile -Raw -Encoding UTF8 }
if ($Action -eq 'model') { if (!$Model) { throw 'Specify -Model' }; $body=@{model=$Model;action=$ModelAction}|ConvertTo-Json -Compress }
$invoke={param($Root,$Action,$JobId,$Body,$Wait,$Key)
    $cfg=Get-Content -LiteralPath (Join-Path $Root 'config.json') -Raw | ConvertFrom-Json
    $token=(Get-Content -LiteralPath (Join-Path $Root 'runtime\api.token') -Raw).Trim()
    $headers=@{Authorization='REDACTED'+$token}; if($Key){$headers['Idempotency-Key']=$Key}; $base=if($cfg.local_api_url){$cfg.local_api_url.TrimEnd('/')}else{'http://127.0.0.1:'+$cfg.port}
    $route=switch($Action){ 'status' {'/v1/status'} 'profile' {'/v1/profile'} 'submit' {'/v1/jobs'} 'job' {"/v1/jobs/$JobId"} 'cancel' {"/v1/jobs/$JobId/cancel"} 'pause' {"/v1/jobs/$JobId/pause"} 'resume' {"/v1/jobs/$JobId/resume"} 'models' {'/v1/models'} 'model' {'/v1/models'} 'metrics' {'/v1/metrics/history'} }
    if ($Action -in @('profile','submit','cancel','pause','resume','model')) { if (!$Body) {$Body='{}'}; $res=Invoke-RestMethod -Uri ($base+$route) -Method Post -Headers $headers -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($Body)) -TimeoutSec 15 }
    else { $res=Invoke-RestMethod -Uri ($base+$route) -Headers $headers -TimeoutSec 15 }
    if ($Wait -and $Action -in @('profile','submit','job','model','resume')) { $id=$res.id; while ($res.state -in @('queued','running','stop_requested')) { Start-Sleep -Seconds 3; $res=Invoke-RestMethod -Uri ($base+'/v1/jobs/'+$id) -Headers $headers -TimeoutSec 15 } }
    $res
}
if ($Server) { Invoke-Command -ComputerName $Server -ScriptBlock $invoke -ArgumentList $ControlRoot,$Action,$JobId,$body,([bool]$Wait),$IdempotencyKey }
else { & $invoke $ControlRoot $Action $JobId $body ([bool]$Wait) $IdempotencyKey }
