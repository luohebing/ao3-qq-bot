param(
    [string]$Destination = ".\backups\ao3_qq_bot_$(Get-Date -Format yyyyMMdd_HHmmss).zip",
    [switch]$IncludeEnv
)

$ErrorActionPreference = "Stop"
$projectRoot = $PSScriptRoot
$python = Join-Path $projectRoot ".venv-bot\Scripts\python.exe"
$destinationPath = if ([System.IO.Path]::IsPathRooted($Destination)) {
    [System.IO.Path]::GetFullPath($Destination)
} else {
    [System.IO.Path]::GetFullPath((Join-Path $projectRoot $Destination))
}
$stage = Join-Path ([System.IO.Path]::GetTempPath()) ("ao3-qq-backup-" + [guid]::NewGuid().ToString("N"))

if (-not (Test-Path -LiteralPath $python)) {
    throw "Isolated runtime not found: $python. Run .\scripts\setup.ps1 first."
}

New-Item -ItemType Directory -Force -Path $stage, (Split-Path -Parent $destinationPath) | Out-Null
Push-Location $projectRoot
try {
    $databaseBackup = Join-Path $stage "database\ao3_qq_bot.db"
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $databaseBackup) | Out-Null
    & $python (Join-Path $projectRoot "scripts\backup_sqlite.py") $databaseBackup
    if ($LASTEXITCODE -ne 0) { throw "SQLite backup failed." }

    foreach ($directory in @("erfen_cats", "erfen_media")) {
        $source = Join-Path $projectRoot "data\$directory"
        if (Test-Path -LiteralPath $source) {
            $stageData = Join-Path $stage "data"
            New-Item -ItemType Directory -Force -Path $stageData | Out-Null
            Copy-Item -LiteralPath $source -Destination (Join-Path $stageData $directory) -Recurse -Force
        }
    }
    $pixivAuth = Join-Path $projectRoot "data\pixiv_auth.json"
    if (Test-Path -LiteralPath $pixivAuth) {
        New-Item -ItemType Directory -Force -Path (Join-Path $stage "data") | Out-Null
        Copy-Item -LiteralPath $pixivAuth -Destination (Join-Path $stage "data\pixiv_auth.json") -Force
    }
    Copy-Item -LiteralPath (Join-Path $projectRoot ".env.example") -Destination (Join-Path $stage "config.env.example") -Force
    if ($IncludeEnv -and (Test-Path -LiteralPath (Join-Path $projectRoot ".env"))) {
        Copy-Item -LiteralPath (Join-Path $projectRoot ".env") -Destination (Join-Path $stage "config.env") -Force
        Write-Warning "The archive includes .env secrets. Treat it as confidential."
    }
    @"
AO3 QQ bot backup
Created: $(Get-Date -Format o)
Included: SQLite database, erfen media, Pixiv refresh-token file when present, and config.env.example.
Excluded: local translation models, logs, rendered message cards, and temporary SQLite WAL/SHM files.
The archive contains credentials if data/pixiv_auth.json is present; store it securely.
"@ | Set-Content -LiteralPath (Join-Path $stage "MANIFEST.txt") -Encoding UTF8

    if (Test-Path -LiteralPath $destinationPath) {
        Remove-Item -LiteralPath $destinationPath -Force
    }
    Compress-Archive -Path (Join-Path $stage "*") -DestinationPath $destinationPath -CompressionLevel Optimal
    Write-Host "Backup archive created: $destinationPath"
}
finally {
    Pop-Location
    Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
}
