param(
    [Parameter(Mandatory=$true)][string]$Source,
    [string]$DataDir = ".\data"
)

$ErrorActionPreference = "Stop"
$projectRoot = $PSScriptRoot
$sourcePath = if ([System.IO.Path]::IsPathRooted($Source)) {
    [System.IO.Path]::GetFullPath($Source)
} else {
    [System.IO.Path]::GetFullPath((Join-Path $projectRoot $Source))
}
$targetData = if ([System.IO.Path]::IsPathRooted($DataDir)) {
    [System.IO.Path]::GetFullPath($DataDir)
} else {
    [System.IO.Path]::GetFullPath((Join-Path $projectRoot $DataDir))
}
if (-not (Test-Path -LiteralPath $sourcePath)) { throw "Backup file not found: $sourcePath" }

$running = @(Get-CimInstance Win32_Process | Where-Object {
    $_.CommandLine -and $_.CommandLine -match "-m\s+ao3_qq_bot"
})
if ($running.Count -gt 0) {
    throw "AO3 bot is still running. Run stop-bot-service.bat first, then retry restore."
}

$stage = Join-Path ([System.IO.Path]::GetTempPath()) ("ao3-qq-restore-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force -Path $stage, $targetData | Out-Null
try {
    if ([System.IO.Path]::GetExtension($sourcePath).ToLowerInvariant() -eq ".zip") {
        Expand-Archive -LiteralPath $sourcePath -DestinationPath $stage -Force
        $databaseSource = Join-Path $stage "database\ao3_qq_bot.db"
        $dataSource = Join-Path $stage "data"
    } else {
        $databaseSource = $sourcePath
        $dataSource = $null
    }
    if (-not (Test-Path -LiteralPath $databaseSource)) {
        throw "The backup does not contain database/ao3_qq_bot.db."
    }

    $stamp = Get-Date -Format yyyyMMdd_HHmmss
    $existing = Join-Path $targetData "ao3_qq_bot.db"
    if (Test-Path -LiteralPath $existing) {
        Copy-Item -LiteralPath $existing -Destination "$existing.before-restore-$stamp.bak" -Force
    }
    foreach ($suffix in @("", "-wal", "-shm")) {
        $sidecar = "$existing$suffix"
        if (Test-Path -LiteralPath $sidecar) { Remove-Item -LiteralPath $sidecar -Force }
    }
    Copy-Item -LiteralPath $databaseSource -Destination $existing -Force

    if ($dataSource -and (Test-Path -LiteralPath $dataSource)) {
        foreach ($directory in @("erfen_cats", "erfen_media")) {
            $sourceDirectory = Join-Path $dataSource $directory
            if (Test-Path -LiteralPath $sourceDirectory) {
                Copy-Item -LiteralPath $sourceDirectory -Destination $targetData -Recurse -Force
            }
        }
        $auth = Join-Path $dataSource "pixiv_auth.json"
        if (Test-Path -LiteralPath $auth) { Copy-Item -LiteralPath $auth -Destination $targetData -Force }
    }
    Write-Host "Restore complete. Review .env and provider settings before starting the bot."
}
finally {
    Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
}
