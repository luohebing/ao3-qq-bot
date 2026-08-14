$ErrorActionPreference = "Stop"
if (-not (Test-Path ".env")) { throw "未找到 .env。请先运行 ./scripts/setup.ps1" }
if (-not (Test-Path ".\.venv-bot\Scripts\python.exe")) { throw 'Isolated runtime missing. Run ./scripts/setup.ps1 first.' }
& .\.venv-bot\Scripts\python -m ao3_qq_bot
