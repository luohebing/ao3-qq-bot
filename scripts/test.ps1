$ErrorActionPreference = "Stop"
if (Get-Command uv -ErrorAction SilentlyContinue) { uv run pytest } else { .\.venv-bot\Scripts\python -m pytest }
