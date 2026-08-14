param([string]$Destination = ".\backups\ao3_qq_bot_$(Get-Date -Format yyyyMMdd_HHmmss).db")
$ErrorActionPreference = "Stop"
if (Get-Command uv -ErrorAction SilentlyContinue) { uv run python scripts/backup_sqlite.py $Destination } else { .\.venv-bot\Scripts\python scripts/backup_sqlite.py $Destination }
Write-Host "备份完成：$Destination"
