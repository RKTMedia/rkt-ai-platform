@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" (
  start "RKT AI Client" ".venv\Scripts\pythonw.exe" -m rkt_client.gui
  exit /b
)
where pythonw.exe >nul 2>nul
if errorlevel 1 (
  python.exe -m rkt_client.gui
  if errorlevel 1 pause
) else (
  start "RKT AI Client" pythonw.exe -m rkt_client.gui
)
