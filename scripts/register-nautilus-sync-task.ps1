# Registers a Windows Scheduled Task that starts the Nautilus daily-sync scheduler at logon.
# The scheduler (apps/trading/data_sync/scheduler.py) uses NautilusTrader's LiveClock to fire
# the daily sync at the time set in config/nautilus_sync.yaml, and catches up a missed run on start.
#
#   powershell -ExecutionPolicy Bypass -File scripts\register-nautilus-sync-task.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\register-nautilus-sync-task.ps1 -Unregister
param(
    [string]$TaskName = "FinanceTradingApp-NautilusDailySync",
    [string]$Python = "",
    [switch]$Unregister
)

if ($Unregister) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Removed scheduled task $TaskName"
    return
}

$repo = Split-Path -Parent $PSScriptRoot
$workDir = Join-Path $repo "apps\trading"
if (-not $Python) { $Python = (Get-Command python).Source }

$action = New-ScheduledTaskAction -Execute $Python -Argument "-m data_sync.scheduler" -WorkingDirectory $workDir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 5) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Description "Starts the NautilusTrader LiveClock scheduler that syncs IBKR daily bars into the Nautilus catalog." -Force | Out-Null
Write-Host "Registered $TaskName (runs at logon). Start it now with: Start-ScheduledTask -TaskName $TaskName"
