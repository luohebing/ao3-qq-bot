$ErrorActionPreference = "Stop"

$projectRoot = $PSScriptRoot
$envFile = Join-Path $projectRoot ".env"
$configDir = Join-Path $projectRoot "tools\NapCat.Shell\config"

if (-not (Test-Path -LiteralPath $envFile)) {
    throw "Environment file not found: $envFile"
}

$settings = @{}
Get-Content -LiteralPath $envFile | ForEach-Object {
    if ($_ -match '^([A-Za-z_][A-Za-z0-9_]*)=(.*)$') {
        $settings[$matches[1]] = $matches[2]
    }
}

$uin = $settings['NAPCAT_QUICK_LOGIN_QQ']
$token = $settings['ONEBOT_ACCESS_TOKEN']
if (-not $uin) {
    throw "NAPCAT_QUICK_LOGIN_QQ is missing from .env"
}
if ($null -eq $token) {
    throw "ONEBOT_ACCESS_TOKEN is missing from .env"
}

$configFile = Join-Path $configDir "onebot11_$uin.json"
if (-not (Test-Path -LiteralPath $configFile)) {
    exit 0
}

$config = Get-Content -LiteralPath $configFile -Raw | ConvertFrom-Json
$config.network.websocketClients = @(
    [pscustomobject]@{
        name = "ao3-qq-bot"
        enable = $true
        url = "ws://127.0.0.1:8080/onebot/v11/ws"
        messagePostFormat = "array"
        reportSelfMessage = $false
        reconnectInterval = 5000
        token = $token
        debug = $false
        heartInterval = 30000
        verifyCertificate = $true
    }
)

$config | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $configFile -Encoding UTF8
Write-Host "NapCat OneBot reverse WebSocket configuration is ready."
