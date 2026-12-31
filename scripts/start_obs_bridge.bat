@echo off
setlocal
cd /d "%~dp0\.."

if not exist ".venv\Scripts\python.exe" (
  echo [HLBK] Python virtual environment not found at .venv\Scripts\python.exe
  pause
  exit /b 1
)

echo [HLBK] Starting Windows 11 OBS Cloud Bridge...
start "HLBK-OBS-Bridge" /min ".venv\Scripts\python.exe" "local_agent\obs_bridge.py"
echo [HLBK] OBS Cloud Bridge started in background. Close or run scripts\stop_obs_bridge.bat to stop.
