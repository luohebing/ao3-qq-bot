$ErrorActionPreference = "Stop"
git pull --ff-only
if (Get-Command uv -ErrorAction SilentlyContinue) { uv sync --extra dev } else { .\.venv-bot\Scripts\python -m pip install -e ".[dev]" }
Write-Host "Update complete. Restart the bot."
