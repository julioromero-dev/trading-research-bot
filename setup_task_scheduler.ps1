# Applies the Task Scheduler and power settings for the daily run. Safe to re-run.
#
#   powershell -ExecutionPolicy Bypass -File setup_task_scheduler.ps1
#
# What it sets on the "TradingResearchBot" task (runs run_daily.bat):
#   - runs on battery, and keeps running if the laptop is unplugged mid-run
#   - wakes the computer to run (works when plugged in; on battery, laptops
#     with Modern Standby like this one often ignore wake timers anyway)
#   - runs as soon as possible after a missed start
#   - triggers: 9:30 AM, then every hour until 3:30 PM (last start before 4 PM),
#     plus 2 minutes after you log on and 1 minute after you unlock
#     (the delay gives Wi-Fi time to reconnect)
#   - never starts a second copy while one is running
# run_guard.py makes every start after a successful run exit immediately, so
# the extra triggers only matter on days the 9:30 run was missed or failed.
#
# Power plan: "Allow wake timers" = Enable, plugged in AND on battery.

$ErrorActionPreference = 'Stop'
$TaskName = 'TradingResearchBot'
$User = "$env:USERDOMAIN\$env:USERNAME"

$task = Get-ScheduledTask -TaskName $TaskName

# --- Settings -----------------------------------------------------------------
$settings = $task.Settings
$settings.DisallowStartIfOnBatteries = $false   # "Start only if on AC power"      -> OFF
$settings.StopIfGoingOnBatteries     = $false   # "Stop if switches to battery"   -> OFF
$settings.WakeToRun                  = $true    # "Wake the computer to run"      -> ON
$settings.StartWhenAvailable         = $true    # "Run ASAP after a missed start" -> ON
$settings.MultipleInstances          = 'IgnoreNew'
$settings.ExecutionTimeLimit         = 'PT2H'

# --- Triggers -----------------------------------------------------------------
$daily = New-ScheduledTaskTrigger -Daily -At '9:30AM'
$daily.Repetition = (New-ScheduledTaskTrigger -Once -At '9:30AM' `
    -RepetitionInterval (New-TimeSpan -Hours 1) `
    -RepetitionDuration (New-TimeSpan -Hours 6 -Minutes 30)).Repetition   # 9:30 ... 15:30

$logon = New-ScheduledTaskTrigger -AtLogOn -User $User
$logon.Delay = 'PT2M'

$unlockClass = Get-CimClass -Namespace 'Root/Microsoft/Windows/TaskScheduler' -ClassName 'MSFT_TaskSessionStateChangeTrigger'
$unlock = New-CimInstance -CimClass $unlockClass -ClientOnly
$unlock.StateChange = 8          # 8 = session unlock
$unlock.UserId      = $User
$unlock.Delay       = 'PT1M'
$unlock.Enabled     = $true

Set-ScheduledTask -TaskName $TaskName -Trigger @($daily, $logon, $unlock) -Settings $settings | Out-Null
Write-Output "Task '$TaskName' updated."

# --- Power plan: allow wake timers on AC and battery ---------------------------
powercfg /setacvalueindex SCHEME_CURRENT SUB_SLEEP RTCWAKE 1
powercfg /setdcvalueindex SCHEME_CURRENT SUB_SLEEP RTCWAKE 1
powercfg /setactive SCHEME_CURRENT
Write-Output "Wake timers enabled (plugged in and on battery)."
