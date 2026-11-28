@echo off
REM ---------------------------------------------------------------------------
REM  job_seeker - one-time Windows setup
REM
REM  Creates .venv, installs the single third-party dependency (openpyxl, used
REM  only for the Excel report) and runs the test suite to confirm the install.
REM ---------------------------------------------------------------------------
setlocal
cd /d "%~dp0"
echo ============================================================
echo   job_seeker - Windows setup
echo ============================================================
echo.

set "PYEXE="
where py >nul 2>nul && set "PYEXE=py -3"
if not defined PYEXE (
    where python >nul 2>nul && set "PYEXE=python"
)
if not defined PYEXE (
    echo [ERROR] Python was not found on PATH.
    echo.
    echo   1. Download Python 3.9 or newer:
    echo      https://www.python.org/downloads/windows/
    echo   2. During installation TICK "Add python.exe to PATH".
    echo   3. Close this window, open a new one, and run setup_windows.bat again.
    echo.
    pause
    exit /b 1
)

echo [1/3] Python found:
%PYEXE% --version
echo.

echo [2/3] Creating virtual environment (.venv) and installing dependencies...
if not exist ".venv" (
    %PYEXE% -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Could not create the virtual environment.
        pause
        exit /b 1
    )
)
".venv\Scripts\python.exe" -m pip install --upgrade pip --quiet
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Dependency installation failed. Check your network or proxy.
    pause
    exit /b 1
)
echo.

echo [3/3] Running the test suite (no network access needed)...
".venv\Scripts\python.exe" -m unittest discover -s tests
if errorlevel 1 (
    echo.
    echo [WARN] Some tests failed. The scanner may still work, but please report this.
) else (
    echo.
    echo All tests passed.
)
echo.
echo ============================================================
echo   Setup complete.
echo.
echo   Next steps:
echo     run.bat --list        see what is configured
echo     run.bat               run a full scan
echo     run.bat --top 15      show the best matches
echo.
echo   To scan automatically every day, run this in PowerShell
echo   as Administrator:
echo     powershell -ExecutionPolicy Bypass -File scripts\install_schedule.ps1
echo ============================================================
pause
