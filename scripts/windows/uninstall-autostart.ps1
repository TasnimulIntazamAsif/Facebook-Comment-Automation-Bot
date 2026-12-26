# Stops and removes the scheduled tasks created by install-autostart.ps1
$ErrorActionPreference = "Continue"
foreach ($name in @("FB Automation - Web", "FB Automation - Worker", "FB Automation - Backup")) {
    if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $name -Confirm:$false
        Write-Host "Removed: $name"
    } else {
        Write-Host "Not installed: $name"
    }
}
