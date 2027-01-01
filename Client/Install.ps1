param([string]$Python='python.exe',[switch]$NoLaunch,[switch]$ProfessionalTools,[switch]$MediaPreview,[switch]$MinimalUX,[switch]$ShortcutsOnly)
$ErrorActionPreference='Stop'
Set-Location -LiteralPath $PSScriptRoot
& $Python -c "import sys; assert sys.version_info >= (3,10)"
if($LASTEXITCODE -ne 0){throw 'Python 3.10+ required.'}
$venv=Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (!$ShortcutsOnly) {
    if (!(Test-Path -LiteralPath $venv)) { & $Python -m venv .venv; if ($LASTEXITCODE -ne 0) { throw 'venv failed' } }
    & $venv -m pip install -r (Join-Path $PSScriptRoot 'requirements-qt.txt')
    if ($LASTEXITCODE -ne 0) { throw 'Qt dependency installation failed' }
    if ($ProfessionalTools) { & $venv -m pip install -r (Join-Path $PSScriptRoot 'requirements-professional.txt'); if ($LASTEXITCODE -ne 0) { throw 'Professional dependencies failed' } }
}
$pyw=Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
if (!(Test-Path -LiteralPath $pyw)) { $pyw=$venv }
$ws=New-Object -ComObject WScript.Shell
if (!(Test-Path -LiteralPath $pyw -PathType Leaf)) { throw 'Install the client before registering its shortcuts.' }
$logo=Join-Path $PSScriptRoot 'rkt_client\rkt-ai.ico'
foreach($folder in @('Desktop','Programs','Startup')){
    $link=$ws.CreateShortcut((Join-Path ([Environment]::GetFolderPath($folder)) 'RKT AI Client.lnk'))
    $link.TargetPath=$pyw
    $link.Arguments=if($folder -eq 'Startup'){'-m rkt_client.gui --tray'}else{'-m rkt_client.gui'}
    $link.WorkingDirectory=$PSScriptRoot
    $link.IconLocation=$logo
    $link.Description='RKT AI Workspace'
    $link.Save()
}
if(!$NoLaunch){Start-Process -FilePath $pyw -ArgumentList '-m','rkt_client.gui' -WorkingDirectory $PSScriptRoot}
