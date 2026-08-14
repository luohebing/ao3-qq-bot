$ErrorActionPreference = "Stop"

$projectRoot = $PSScriptRoot
$python = Join-Path $projectRoot ".venv-bot\Scripts\python.exe"
$logDir = Join-Path $projectRoot "logs"
$napcatDir = Join-Path $projectRoot "tools\NapCat.Shell"
$napcatLauncher = Join-Path $napcatDir "launcher.bat"
$napcatStartScript = Join-Path $projectRoot "start-napcat.ps1"

if (-not (Test-Path -LiteralPath $python)) {
    throw "Bot Python environment not found: $python"
}
if (-not (Test-Path -LiteralPath $napcatLauncher)) {
    throw "NapCat launcher not found: $napcatLauncher"
}

New-Item -ItemType Directory -Force -Path $logDir | Out-Null

# NapCat needs elevation to inject into QQ. It owns the QQ start, so do not
# start QQ.exe directly here: that would launch an unmodified client.
Start-Process -FilePath "powershell.exe" `
    -ArgumentList "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $napcatStartScript `
    -Verb RunAs `
    -WindowStyle Hidden
Write-Host "Starting QQ through NapCat; approve the Windows prompt if shown."
Start-Sleep -Seconds 18

# Stop only the AO3 bot processes, leaving other Python processes untouched.
$oldBotProcesses = Get-CimInstance Win32_Process | Where-Object {
    $_.CommandLine -and $_.CommandLine -match "-m\s+ao3_qq_bot"
}
foreach ($process in $oldBotProcesses) {
    Stop-Process -Id $process.ProcessId -Force -ErrorAction SilentlyContinue
}

# Some Windows Python builds do not expose CommandLine through WMI.  In that
# case the command-line scan above cannot see the existing bot, leaving port
# 8080 occupied and making the new instance exit immediately.  The bot owns
# this loopback listener, so also stop its listener owner explicitly.
$listenerOwners = @(Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort 8080 -State Listen -ErrorAction SilentlyContinue |
    Select-Object -ExpandProperty OwningProcess -Unique)
foreach ($processId in $listenerOwners) {
    if ($processId -and $processId -ne $PID) {
        Stop-Process -Id ([int]$processId) -Force -ErrorAction SilentlyContinue
    }
}
if ($listenerOwners.Count -gt 0) {
    Start-Sleep -Milliseconds 500
}

$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$stdoutLog = Join-Path $logDir "bot-$stamp.out.log"
$stderrLog = Join-Path $logDir "bot-$stamp.err.log"

# Keep redirected NoneBot/loguru output readable even when the interactive
# Windows session uses the GBK code page. This also prevents emoji from
# raising UnicodeEncodeError and hiding the useful traceback.
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
$child = Start-Process `
    -FilePath $python `
    -ArgumentList "-m", "ao3_qq_bot" `
    -WorkingDirectory $projectRoot `
    -RedirectStandardOutput $stdoutLog `
    -RedirectStandardError $stderrLog `
    -WindowStyle Hidden `
    -PassThru

Write-Host "Bot service started in background (PID $($child.Id))."
Write-Host "Log: $stdoutLog"
Write-Host "Error log: $stderrLog"
