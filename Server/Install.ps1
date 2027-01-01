param([string]$Python = 'python.exe', [string]$AgentRoot = (Join-Path $env:ProgramData 'RKT AI\Agent'), [switch]$AutoStart, [switch]$BootService, [switch]$NoLaunch, [switch]$NoShortcut, [switch]$NoMedia, [switch]$ProfessionalTools, [string]$Domain = "")
$ErrorActionPreference='Stop'
Set-Location -LiteralPath $PSScriptRoot
if (!(Test-Path -LiteralPath (Join-Path $AgentRoot 'rkt_agent\engine.py'))) {
    if (Test-Path -LiteralPath $AgentRoot) { if (Get-ChildItem -LiteralPath $AgentRoot -Force | Select-Object -First 1) { throw 'AgentRoot is nonempty but has no compatible engine. Choose an empty directory or merge the existing implementation.' } }
    New-Item -ItemType Directory -Force -Path $AgentRoot | Out-Null
    Copy-Item -Path (Join-Path $PSScriptRoot 'Agent\*') -Destination $AgentRoot -Recurse -Force
}
& $Python -c "import sys; assert sys.version_info >= (3,10)"
if ($LASTEXITCODE -ne 0) { throw 'Python 3.10+ required (not embedded Python).' }
$venv=Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (!(Test-Path -LiteralPath $venv)) { & $Python -m venv .venv; if ($LASTEXITCODE -ne 0) { throw 'venv failed' } }
try {
    # Windows PowerShell can turn redirected native stderr (including pip notices) into terminating errors.
    $ErrorActionPreference='Continue'
    & $venv -m pip --disable-pip-version-check install -r requirements.txt -r requirements-qt.txt
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed' }
    if ($ProfessionalTools) { & $venv -m pip --disable-pip-version-check install -r (Join-Path $PSScriptRoot 'Agent\requirements-professional.txt'); if ($LASTEXITCODE -ne 0) { throw 'Professional dependencies failed' } }
} finally { $ErrorActionPreference='Stop' }
# Apply the shared agent loop and residency integration to the existing agent. No deletion of user data.
& $venv integration/install_integration.py $AgentRoot
if ($LASTEXITCODE -ne 0) { throw 'Integration patch failed; merge indicated insertion points.' }
if (!(Test-Path -LiteralPath 'config.json')) {
    & $venv -c "import json,sys; from pathlib import Path; c=json.loads(Path('config.example.json').read_text()); c['agent_root']=sys.argv[1]; Path('config.json').write_text(json.dumps(c,indent=2),encoding='utf-8')" $AgentRoot
    if ($LASTEXITCODE -ne 0) { throw 'Config setup failed' }
}
if ($NoMedia -or $Domain) {
    & $venv -c "import json,sys; from pathlib import Path; p=Path('config.json'); c=json.loads(p.read_text(encoding='utf-8-sig')); c.update({'media_enabled':False} if sys.argv[1]=='True' else {}); c.update({'domain':sys.argv[2]} if len(sys.argv)>2 and sys.argv[2] else {}); p.write_text(json.dumps(c,indent=2),encoding='utf-8')" ([string]$NoMedia.IsPresent) $Domain
    if ($LASTEXITCODE -ne 0) { throw 'Compute-only configuration failed' }
}
New-Item -ItemType Directory -Force -Path 'runtime' | Out-Null
# Protect tokens, job prompts and local results from other ordinary local accounts.
$sid=[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
& icacls.exe (Join-Path $PSScriptRoot 'runtime') /inheritance:r /grant:r "*$($sid):(OI)(CI)F" '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Runtime ACL setup failed' }
& $venv -c "from rkt_control.service import init_token; init_token()" 
if ($LASTEXITCODE -ne 0) { throw 'Token initialization failed' }
# Desktop shortcut for this Windows account.
if (!$NoShortcut) {
    $ws=New-Object -ComObject WScript.Shell
    $link=$ws.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'RKT AI Control Center.lnk'))
    $link.TargetPath=Join-Path $PSScriptRoot 'Start-Control.cmd'; $link.WorkingDirectory=$PSScriptRoot; $link.Description='RKT AI Server tray and model controller'; $link.Save()
}
if ($AutoStart) { & (Join-Path $PSScriptRoot 'Set-Autostart.ps1') -Enabled $true }
if ($BootService) { & (Join-Path $PSScriptRoot 'Set-BootService.ps1') }
if (!$NoLaunch) { & (Join-Path $PSScriptRoot 'Start-Control.ps1') }
