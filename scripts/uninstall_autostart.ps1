$ErrorActionPreference = "SilentlyContinue"
Unregister-ScheduledTask -TaskName "HLBK_OBS_Bridge" -Confirm:$false
Write-Host "[HLBK] Removed Task Scheduler autostart: HLBK_OBS_Bridge"
