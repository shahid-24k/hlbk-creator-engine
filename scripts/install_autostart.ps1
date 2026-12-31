$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PythonExe = Join-Path $RepoRoot ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $PythonExe)) {
    $PythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
}
$ScriptPath = Join-Path $RepoRoot "local_agent\obs_bridge.py"

$Action = New-ScheduledTaskAction -Execute $PythonExe -Argument "`"$ScriptPath`"" -WorkingDirectory $RepoRoot
$Trigger = New-ScheduledTaskTrigger -AtLogOn
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask -TaskName "HLBK_OBS_Bridge" -Action $Action -Trigger $Trigger -Settings $Settings -Description "HLBK Creator Engine outbound Windows 11 OBS Studio cloud bridge" -Force | Out-Null
Write-Host "[HLBK] Installed Task Scheduler autostart: HLBK_OBS_Bridge"
