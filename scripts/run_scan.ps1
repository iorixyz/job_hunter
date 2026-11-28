<#
    job_seeker - the actual body of the scheduled scan.

    Kept separate from the task registration so the same command can be run by
    hand. It logs to logs\scan.log (the Python process adds its own rotation)
    and also to logs\scheduler.log for anything that fails before Python starts.
#>
$ErrorActionPreference = "Continue"

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$logDir = Join-Path $root "logs"
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir | Out-Null }
$schedulerLog = Join-Path $logDir "scheduler.log"

function Write-Log($message) {
    $line = "{0} {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $message
    Add-Content -Path $schedulerLog -Value $line
}

$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Log "[ERROR] .venv\Scripts\python.exe not found - run setup_windows.bat"
    exit 1
}

Write-Log "scan starting"
try {
    & $python (Join-Path $root "run.py") *>> $schedulerLog
    $code = $LASTEXITCODE
    Write-Log "scan finished with exit code $code"
    exit $code
} catch {
    Write-Log "[ERROR] $($_.Exception.Message)"
    exit 1
}
