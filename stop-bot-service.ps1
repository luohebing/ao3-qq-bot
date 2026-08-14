$ErrorActionPreference = "Stop"

# Stop only this project's NoneBot process. NapCat/QQ and Clash/Mihomo are
# intentionally left running so a bot restart does not force a QQ login.
$botProcesses = @(Get-CimInstance Win32_Process | Where-Object {
    $_.CommandLine -and $_.CommandLine -match "-m\s+ao3_qq_bot"
})

foreach ($process in $botProcesses) {
    Stop-Process -Id ([int]$process.ProcessId) -Force -ErrorAction SilentlyContinue
    Write-Host "Stopped AO3 bot process $($process.ProcessId)."
}

if ($botProcesses.Count -gt 0) {
    Start-Sleep -Milliseconds 500
} else {
    Write-Host "No AO3 bot process was found. NapCat/QQ was not changed."
}
