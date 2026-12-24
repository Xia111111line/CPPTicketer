@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-cppticketer.ps1" %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
    echo.
    echo CPPticketer did not start. Read the message above or check webui\logs\server.err.log
    pause
)
exit /b %RC%
