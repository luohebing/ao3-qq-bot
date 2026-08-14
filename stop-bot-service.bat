@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0stop-bot-service.ps1"
if errorlevel 1 (
  echo.
  echo Stop failed. Check the PowerShell error above.
) else (
  echo.
  echo AO3 bot stopped. NapCat/QQ and Clash/Mihomo were left running.
)
echo.
pause
