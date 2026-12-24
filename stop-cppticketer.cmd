@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0stop-cppticketer.ps1" %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
    echo.
    echo CPPticketer did not stop cleanly. Read the message above.
    pause
)
exit /b %RC%
