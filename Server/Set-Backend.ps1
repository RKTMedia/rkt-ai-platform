# Configure actual registered model/backend on either host. Does not install models or modify credentials.
param([Parameter(Mandatory=$true)][ValidateSet('ollama','openai')][string]$Kind,
      [Parameter(Mandatory=$true)][string]$Url,
      [Parameter(Mandatory=$true)][string]$Model,
      [ValidateSet(8192,16384,32768,65536,98304,131072)][int]$Context = 65536,
      [switch]$LlamaRouter, [switch]$NoVision)
$ErrorActionPreference='Stop'
Set-Location -LiteralPath $PSScriptRoot
$py=Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (!(Test-Path -LiteralPath $py)) { throw 'Run Install.ps1 -NoLaunch first' }
# Use JSON input, not interpolated code or secrets. Stop worker before changing backend.
$inputJson=@{kind=$Kind;url=$Url;model=$Model;context=$Context;router=$LlamaRouter.IsPresent;vision=(!$NoVision.IsPresent)}|ConvertTo-Json -Compress
$inputJson | & $py -c "import json,sys; from pathlib import Path; from rkt_control.service import config,atomic; from urllib.parse import urlsplit; x=json.load(sys.stdin); u=urlsplit(x['url']); assert u.scheme in ('http','https') and u.hostname and not u.username and not u.password and not u.query and not u.fragment; assert x['model'].strip(); root=Path(config()['agent_root']); p=root/'config/local.json'; c=json.loads(p.read_text(encoding='utf-8-sig')) if p.exists() else {}; c.setdefault('backend',{}).update({k:x[k] for k in ('kind','url','model','vision')}); c.setdefault('profiles',{}).setdefault('professional',{})['context']=x['context']; c.setdefault('residency',{})['llama_router']=x['router']; atomic(p,c); print('Backend configuration saved. Start service and verify registered model.')"
if ($LASTEXITCODE -ne 0) { throw 'Backend configuration failed' }
