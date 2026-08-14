#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${PYTHON:-$ROOT/.venv/bin/python}"
DEST="${1:-$ROOT/backups/ao3_qq_bot_$(date +%Y%m%d_%H%M%S).tar.gz}"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

if [[ ! -x "$PYTHON" ]]; then
  echo "Python runtime not found: $PYTHON" >&2
  echo "Create the venv first or set PYTHON=/path/to/python." >&2
  exit 1
fi

mkdir -p "$STAGE/database" "$(dirname "$DEST")"
cd "$ROOT"
"$PYTHON" scripts/backup_sqlite.py "$STAGE/database/ao3_qq_bot.db"
for directory in erfen_cats erfen_media; do
  if [[ -d "data/$directory" ]]; then
    mkdir -p "$STAGE/data"
    cp -a "data/$directory" "$STAGE/data/"
  fi
done
if [[ -f data/pixiv_auth.json ]]; then
  mkdir -p "$STAGE/data"
  cp -a data/pixiv_auth.json "$STAGE/data/"
fi
cp .env.example "$STAGE/config.env.example"
cat > "$STAGE/MANIFEST.txt" <<EOF
AO3 QQ bot backup
Created: $(date --iso-8601=seconds)
Included: SQLite database, erfen media, Pixiv refresh-token file when present, and config.env.example.
Excluded: local translation models, logs, rendered message cards, and temporary SQLite WAL/SHM files.
EOF
tar -czf "$DEST" -C "$STAGE" .
echo "Backup archive created: $DEST"
