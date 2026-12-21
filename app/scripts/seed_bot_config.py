"""
app/scripts/seed_bot_config.py

Run once after the migration:

    python -m app.scripts.seed_bot_config

Copies data/*.json into the bot_config table. A key that already exists is left
untouched, so running it again never overwrites a doctor's edit.
"""

import json
from pathlib import Path

from app.services.shared.bot_config import CONFIG_KEYS, read_value, save_config

DATA_DIR = Path(__file__).resolve().parents[2] / "data"


def main() -> None:
    for key in CONFIG_KEYS:
        if read_value(key) is not None:
            print(f"skip   {key}  (already in the database)")
            continue
        path = DATA_DIR / f"{key}.json"
        value = json.loads(path.read_text(encoding="utf-8"))
        row = save_config(key, value, updated_by="seed")
        print(f"seeded {key}  (version {row['version']})")


if __name__ == "__main__":
    main()