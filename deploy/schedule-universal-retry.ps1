# Registers a Windows Task Scheduler job that runs the Universal registration outbox every 5 minutes.
# Run once from an elevated PowerShell on the backend server. Adjust the two paths if the install differs.
# The job needs the same environment (.env) as the Django backend; it reads backend\.env itself.
param(
  [string]$Backend = "E:\gstr\backend",
  [string]$TaskName = "GSTR2Tally-Universal-Retry",
  [int]$EveryMinutes = 5
)
$python = Join-Path $Backend ".venv\Scripts\python.exe"
$action = New-ScheduledTaskAction -Execute $python -Argument "manage.py universal_retry_failed" -WorkingDirectory $Backend
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes $EveryMinutes)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 4) -StartWhenAvailable
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -RunLevel Highest -Force | Out-Null
Write-Host "Registered '$TaskName' (every $EveryMinutes min). Test: Start-ScheduledTask -TaskName $TaskName"
# On Linux hosts use cron instead:  */5 * * * * cd /path/backend && .venv/bin/python manage.py universal_retry_failed
# The job is safe to run concurrently (rows are claimed atomically) and does nothing while NEXUS_UNIVERSAL_ENABLED=false
# except release stale claims; it never touches LEGACY customers.
