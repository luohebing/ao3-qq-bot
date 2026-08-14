@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0backup-bot-data.ps1"
if errorlevel 1 (
  echo.
  echo Backup failed. Check the PowerShell error above.
) else (
  echo.
  echo Backup complete. Keep the ZIP private because it may contain a Pixiv token.
)
echo.
pause
