<#
Registers two Windows scheduled tasks so the web server and the worker start
automatically and restart if they crash:

  FB Automation - Web      runs scripts\windows\start-web.ps1
  FB Automation - Worker   runs scripts\windows\start-worker.ps1
  FB Automation - Backup   runs scripts\windows\backup-db.ps1 every day at 02:00
                           (or as soon as the PC is on, if it was off then)

By default they start when you log in. With -AtStartup they start when the PC
boots, even before anyone logs in (run PowerShell as Administrator for that).

  powershell -ExecutionPolicy Bypass -File scripts\windows\install-autostart.ps1
  powershell -ExecutionPolicy Bypass -File scripts\windows\install-autostart.ps1 -AtStartup
#>
param([switch]$AtStartup)
$ErrorActionPreference = "Stop"

$tasks = @{
    "FB Automation - Web"    = Join-Path $PSScriptRoot "start-web.ps1"
    "FB Automation - Worker" = Join-Path $PSScriptRoot "start-worker.ps1"
}

if ($AtStartup) {
    $trigger = New-ScheduledTaskTrigger -AtStartup
    $principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType S4U -RunLevel Limited
} else {
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
    $principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
}

# Restart every minute after a crash; never time out
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -StartWhenAvailable

foreach ($name in $tasks.Keys) {
    $action = New-ScheduledTaskAction -Execute "powershell.exe" `
        -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$($tasks[$name])`""
    Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Principal $principal `
        -Settings $settings -Force | Out-Null
    Write-Host "Registered: $name"
}
# Daily database backup
$backupAction = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$(Join-Path $PSScriptRoot 'backup-db.ps1')`""
$backupSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName "FB Automation - Backup" -Action $backupAction `
    -Trigger (New-ScheduledTaskTrigger -Daily -At "02:00") -Principal $principal -Settings $backupSettings -Force | Out-Null
Write-Host "Registered: FB Automation - Backup (daily 02:00)"

Write-Host ""
Write-Host "Start them now with:  Start-ScheduledTask -TaskName 'FB Automation - Web'; Start-ScheduledTask -TaskName 'FB Automation - Worker'"
Write-Host "Remove them with:     powershell -ExecutionPolicy Bypass -File scripts\windows\uninstall-autostart.ps1"
