<#
    job_seeker - remove the daily scheduled task.
#>
[CmdletBinding()]
param([string]$TaskName = "job_seeker daily scan")

$ErrorActionPreference = "Stop"

if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Removed scheduled task '$TaskName'." -ForegroundColor Green
} else {
    Write-Host "No scheduled task named '$TaskName' was found."
}
