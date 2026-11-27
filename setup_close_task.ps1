# Creates the "TradingResearchBot-Close" task (fix plan G2): a short run at
# 16:05 New York time on weekdays that closes bot trades at the end of their
# 5-trading-day window (21:00 UTC on day 5). It runs oanda_reconcile.py, which
# also records fills, and only closes trades within 70 minutes of their
# window end (see CLOSE_LEAD_MINUTES in oanda_reconcile.py):
#     16:05 New York = 20:05 UTC in summer (EDT) / 21:05 UTC in winter (EST),
# both while the market is still open (it closes at 17:00 New York).
#
# The task is created DISABLED, like the paused daily task. Enable both
# together when you resume (docs/PAUSE_AND_RESUME.md):
#     Enable-ScheduledTask -TaskName "TradingResearchBot-Close"
#
#   powershell -ExecutionPolicy Bypass -File setup_close_task.ps1
#
# Safe to re-run: it replaces the task with the same settings.
# NOTE: the trigger time is in this computer's local time zone; this assumes
# the laptop is set to New York (Eastern) time, like the daily 9:30 task.

$ErrorActionPreference = 'Stop'
$TaskName = 'TradingResearchBot-Close'
$Bat = Join-Path $PSScriptRoot 'run_close.bat'

$action   = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument "/c `"$Bat`""
$trigger  = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At '4:05PM'
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
            -WakeToRun -ExecutionTimeLimit (New-TimeSpan -Minutes 15) -MultipleInstances IgnoreNew
# StartWhenAvailable is deliberately OFF: a missed 16:05 run is not replayed at a
# random later time; the next morning's daily run closes the trade instead.

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Disable-ScheduledTask -TaskName $TaskName | Out-Null
Get-ScheduledTask -TaskName $TaskName | Format-List TaskName, State
Write-Host "Created (disabled). Enable it together with TradingResearchBot when you resume."
