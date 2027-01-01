$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PythonExe = Join-Path $RepoRoot ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $PythonExe)) {
    $PythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
}
$ScriptPath = Join-Path $RepoRoot "local_agent\obs_bridge.py"

try {
    $Action = New-ScheduledTaskAction -Execute $PythonExe -Argument "`"$ScriptPath`"" -WorkingDirectory $RepoRoot
    $Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
    $Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskName "HLBK_OBS_Bridge" -Action $Action -Trigger $Trigger -Settings $Settings -Description "HLBK Creator Engine outbound Windows 11 OBS Studio cloud bridge" -Force | Out-Null
    Write-Host "[HLBK] Installed Task Scheduler autostart: HLBK_OBS_Bridge"
} catch {
    $StartupDir = [Environment]::GetFolderPath("Startup")
    $VbsPath = Join-Path $StartupDir "HLBK_OBS_Bridge.vbs"
    $VbsContent = "Set WshShell = CreateObject(`"WScript.Shell`")`r`nWshShell.CurrentDirectory = `"$RepoRoot`"`r`nWshShell.Run `"`"`"$PythonExe`"`" `"`"$ScriptPath`"`"`", 0, False`r`n"
    Set-Content -Path $VbsPath -Value $VbsContent -Encoding ASCII
    Write-Host "[HLBK] Installed per-user Startup autostart: $VbsPath"
}
