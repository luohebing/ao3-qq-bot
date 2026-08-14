$ErrorActionPreference = "Stop"

$projectRoot = $PSScriptRoot
$napcatDir = Join-Path $projectRoot "tools\NapCat.Shell"
$launcher = Join-Path $napcatDir "launcher.bat"
$logDir = Join-Path $projectRoot "logs"
$logFile = Join-Path $logDir "napcat-launch.log"
$envFile = Join-Path $projectRoot ".env"
$onebotSetup = Join-Path $projectRoot "configure-napcat-onebot.ps1"

New-Item -ItemType Directory -Force -Path $logDir | Out-Null
if (-not (Test-Path -LiteralPath $launcher)) {
    throw "NapCat launcher not found: $launcher"
}

Set-Location -LiteralPath $napcatDir
$quickLoginUin = ""
if (Test-Path -LiteralPath $envFile) {
    $line = Get-Content -LiteralPath $envFile | Where-Object { $_ -match '^NAPCAT_QUICK_LOGIN_QQ=' } | Select-Object -First 1
    if ($line) {
        $quickLoginUin = ($line -split '=', 2)[1].Trim()
    }
}

if ($quickLoginUin) {
    & $onebotSetup
    & $launcher $quickLoginUin *>> $logFile
} else {
    & $launcher *>> $logFile
}
