"""Create the 7 worksheets with headers (safe to run again).

    python -m agent.setup_sheets
"""
from __future__ import annotations

import sys

from .config import SETTINGS
from .sheets import TABLES, SheetsDB


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    db = SheetsDB(str(SETTINGS.service_account_file), SETTINGS.sheet_id)
    created = db.ensure_tables()
    print("created:", "、".join(created) if created else "（都已存在）")
    print("tables:", "、".join(TABLES))


if __name__ == "__main__":
    main()
