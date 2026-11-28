@echo off
REM ---------------------------------------------------------------------------
REM  job_seeker - Windows launcher
REM
REM  Runs one scan. If a virtual environment was created by setup_windows.bat it
REM  is used automatically; otherwise the system Python is used.
REM
REM  Usage:
REM     run.bat                  scan every enabled company
REM     run.bat --source apple   scan one company
REM     run.bat --list           show what is stored (no scan)
REM     run.bat --top 15         show the best matches
REM     run.bat --html-only      skip the Excel report
REM     run.bat --help           all options
REM ---------------------------------------------------------------------------
setlocal
cd /d "%~dp0"

set "PYEXE="
if exist ".venv\Scripts\python.exe" set "PYEXE=.venv\Scripts\python.exe"

if not defined PYEXE (
    where py >nul 2>nul && set "PYEXE=py -3"
)
if not defined PYEXE (
    where python >nul 2>nul && set "PYEXE=python"
)
if not defined PYEXE (
    echo.
    echo [ERROR] Python not found.
    echo         Install Python 3.9 or newer from https://www.python.org/downloads/windows/
    echo         and tick "Add python.exe to PATH" during setup.
    echo         Then run setup_windows.bat again.
    echo.
    exit /b 1
)

%PYEXE% run.py %*
exit /b %ERRORLEVEL%
