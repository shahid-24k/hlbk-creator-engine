$ErrorActionPreference = "SilentlyContinue"
Unregister-ScheduledTask -TaskName "HLBK_OBS_Bridge" -Confirm:$false
$StartupVbs = Join-Path ([Environment]::GetFolderPath("Startup")) "HLBK_OBS_Bridge.vbs"
if (Test-Path $StartupVbs) {
    Remove-Item $StartupVbs -Force
}
Write-Host "[HLBK] Removed autostart for HLBK_OBS_Bridge"
