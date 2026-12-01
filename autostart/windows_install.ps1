# Registers JobGrab to start at logon (hidden window) and wakes the PC for the 09:00 / 18:00 runs.
# Run once in PowerShell:  powershell -ExecutionPolicy Bypass -File autostart\windows_install.ps1
$dir    = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$python = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $python) { $python = (Get-Command python.exe).Source }
$action   = New-ScheduledTaskAction -Execute $python -Argument "run.py" -WorkingDirectory $dir
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit 0
Register-ScheduledTask -TaskName "JobGrab" -Action $action -Trigger (New-ScheduledTaskTrigger -AtLogOn) -Settings $settings -Force
# Wake-from-sleep triggers so the scheduled cycles are not missed (needs "Allow wake timers" in power options)
$wake = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable
$noop = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c exit"
Register-ScheduledTask -TaskName "JobGrab-wake-0855" -Action $noop -Trigger (New-ScheduledTaskTrigger -Daily -At 08:55) -Settings $wake -Force
Register-ScheduledTask -TaskName "JobGrab-wake-1755" -Action $noop -Trigger (New-ScheduledTaskTrigger -Daily -At 17:55) -Settings $wake -Force
Start-ScheduledTask -TaskName "JobGrab"
Write-Host "JobGrab installed. Open http://127.0.0.1:8765"
