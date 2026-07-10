@echo off
REM File Mover - one-click build
REM Double-click this file to build BOTH the portable exe and the installer.
REM
REM It just wraps build.ps1, bypassing PowerShell's execution policy for this
REM single run only (it does NOT change your system-wide policy).

cd /d "%~dp0"

echo.
echo ============================================
echo   File Mover - building portable + installer
echo ============================================
echo.

REM Make sure PyInstaller is available before we start
python -m PyInstaller --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] PyInstaller is not installed for this Python interpreter.
    echo.
    echo Install the build dependencies with:
    echo     python -m pip install pyinstaller sv-ttk pywinstyles send2trash
    echo.
    pause
    exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0build.ps1" %*
set "BUILD_RESULT=%ERRORLEVEL%"

echo.
if "%BUILD_RESULT%"=="0" (
    echo [SUCCESS] Build finished. Check the Installer_Output folder.
) else (
    echo [FAILED] Build exited with code %BUILD_RESULT%. Scroll up for the error.
)

echo.
pause
exit /b %BUILD_RESULT%
