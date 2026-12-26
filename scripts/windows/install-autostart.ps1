<#
Registers two Windows scheduled tasks so the web server and the worker start
automatically and restart if they crash:

  FB Automation - Web      runs scripts\windows\start-web.ps1
  FB Automation - Worker   runs scripts\windows\start-worker.ps1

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
Write-Host ""
Write-Host "Start them now with:  Start-ScheduledTask -TaskName 'FB Automation - Web'; Start-ScheduledTask -TaskName 'FB Automation - Worker'"
Write-Host "Remove them with:     powershell -ExecutionPolicy Bypass -File scripts\windows\uninstall-autostart.ps1"
