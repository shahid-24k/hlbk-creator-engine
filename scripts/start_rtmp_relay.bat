@echo off
setlocal
cd /d "%~dp0\.."

if not exist ".venv\Scripts\python.exe" (
  echo [HLBK] Python virtual environment not found at .venv\Scripts\python.exe
  pause
  exit /b 1
)

echo [HLBK] Starting Single-Ingest RTMP Relay (OBS -> Twitch + YouTube)...
start "HLBK-RTMP-Relay" /min ".venv\Scripts\python.exe" "local_agent\rtmp_relay.py"
echo [HLBK] RTMP Relay listening on rtmp://127.0.0.1:1935/live/hlbk_stream
