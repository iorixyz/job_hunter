<#
    job_seeker - register a daily Windows Scheduled Task.

    Run this ONCE, from an elevated (Administrator) PowerShell:

        powershell -ExecutionPolicy Bypass -File scripts\install_schedule.ps1

    Options:
        -Time "09:30"     time of day to run (24h, default 09:30)
        -TaskName "..."   scheduled task name

    The task runs whether or not the user is logged in, starts even on battery,
    and is allowed to run for up to 2 hours.
#>
[CmdletBinding()]
param(
    [string]$Time = "09:30",
    [string]$TaskName = "job_seeker daily scan"
)

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"

if (-not (Test-Path $python)) {
    Write-Host "[ERROR] Virtual environment not found:" -ForegroundColor Red
    Write-Host "        $python"
    Write-Host "        Run setup_windows.bat first."
    exit 1
}

$runner = Join-Path $root "scripts\run_scan.ps1"
if (-not (Test-Path $runner)) {
    Write-Host "[ERROR] Missing $runner" -ForegroundColor Red
    exit 1
}

Write-Host "Registering scheduled task '$TaskName' for $Time ..."

$action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$runner`"" `
    -WorkingDirectory $root

$trigger = New-ScheduledTaskTrigger -Daily -At $Time

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2) `
    -MultipleInstances IgnoreNew

if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "  (replaced the existing task)"
}

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Description "Scans company career sites for new Shanghai/Shenzhen jobs and writes output\jobs.html" | Out-Null

Write-Host ""
Write-Host "Done. The scan will run daily at $Time." -ForegroundColor Green
Write-Host ""
Write-Host "Useful commands:"
Write-Host "  Start-ScheduledTask -TaskName '$TaskName'      # run it now"
Write-Host "  Get-ScheduledTaskInfo -TaskName '$TaskName'    # last result"
Write-Host "  powershell -ExecutionPolicy Bypass -File scripts\uninstall_schedule.ps1"
