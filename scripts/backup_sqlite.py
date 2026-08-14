from __future__ import annotations

import argparse
from pathlib import Path

from ao3_qq_bot.database import Database
from ao3_qq_bot.settings import Settings


def main() -> None:
    parser = argparse.ArgumentParser(description="Create a consistent SQLite backup for the AO3 QQ bot.")
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    destination: Path = args.destination.expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    Database(Settings().resolved_database_url).backup(destination)
    print(destination)


if __name__ == "__main__":
    main()
