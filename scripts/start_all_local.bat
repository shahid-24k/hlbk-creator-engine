@echo off
setlocal
call "%~dp0start_obs_bridge.bat"
call "%~dp0start_rtmp_relay.bat"
echo [HLBK] All local streaming services started. Run scripts\stop_obs_bridge.bat to stop.
