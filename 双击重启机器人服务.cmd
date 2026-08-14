@echo off
setlocal
cd /d "%~dp0"
schtasks.exe /Run /TN "AO3QQBot-Start" >nul 2>&1
if errorlevel 1 (
  echo The elevated startup task is unavailable; using the direct launcher.
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0restart-bot-service.ps1"
)
if errorlevel 1 (
  echo.
  echo Start failed. Check the error above.
) else (
  echo Startup requested. Check logs if the bot does not respond after about 30 seconds.
)
echo.
pause
