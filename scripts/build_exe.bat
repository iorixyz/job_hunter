@echo off
REM ---------------------------------------------------------------------------
REM  OPTIONAL: build a standalone job_seeker.exe with PyInstaller.
REM
REM  This must be run ON WINDOWS. PyInstaller cannot cross-compile: a Windows
REM  executable can only be produced on Windows (a Mac or Linux build makes a
REM  binary for that platform, not for Windows).
REM
REM  The result is dist\job_seeker.exe - no Python installation required on the
REM  machine that runs it. Note that it still needs network access, and the
REM  config.json / resume files stay external (read from the folder next to the
REM  executable), so the .exe is not a fully self-contained bundle of your data.
REM ---------------------------------------------------------------------------
setlocal
cd /d "%~dp0\.."

set "PYEXE=.venv\Scripts\python.exe"
if not exist "%PYEXE%" (
    echo [ERROR] Run setup_windows.bat first.
    pause
    exit /b 1
)

echo Installing PyInstaller into .venv ...
"%PYEXE%" -m pip install --upgrade pyinstaller
if errorlevel 1 (
    echo [ERROR] Could not install PyInstaller.
    pause
    exit /b 1
)

echo.
echo Building dist\job_seeker.exe ...
"%PYEXE%" -m PyInstaller ^
    --noconfirm ^
    --clean ^
    --onefile ^
    --name job_seeker ^
    --hidden-import openpyxl ^
    --collect-submodules openpyxl ^
    run.py

if errorlevel 1 (
    echo.
    echo [ERROR] Build failed.
    pause
    exit /b 1
)

echo.
echo ============================================================
echo   Built: dist\job_seeker.exe
echo.
echo   Copy these next to the .exe before running it:
echo     config.json, secrets.json (optional), resume\, output\
echo   or simply run it from this project folder.
echo ============================================================
pause
