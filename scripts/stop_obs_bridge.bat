@echo off
echo [HLBK] Stopping local OBS Bridge processes...
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*obs_bridge.py*' -or $_.CommandLine -like '*rtmp_relay.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
echo [HLBK] Stopped.
