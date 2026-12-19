"""In-memory stand-in for SheetsDB (same methods), for offline tests that must not touch Google Sheets."""
from __future__ import annotations

from typing import Any

from agent.sheets import TABLES, _cell


class FakeDB:
    def __init__(self):
        self.data: dict[str, list[list[str]]] = {t: [] for t in TABLES}

    def rows(self, table: str, max_age: float = 5.0) -> list[dict[str, Any]]:
        headers = TABLES[table]
        out = []
        for i, row in enumerate(self.data[table], start=2):
            rec = {h: row[j] for j, h in enumerate(headers)}
            rec["_row"] = i
            out.append(rec)
        return out

    def fresh(self, table: str) -> list[dict[str, Any]]:
        return self.rows(table)

    def append(self, table: str, records: list[dict[str, Any]]) -> None:
        self.data[table] += [[_cell(r.get(h, "")) for h in TABLES[table]] for r in records]

    def update_row(self, table: str, row: int, record: dict[str, Any]) -> None:
        self.data[table][row - 2] = [_cell(record.get(h, "")) for h in TABLES[table]]

    def clear(self, table: str) -> None:
        self.data[table] = []

    def ensure_tables(self) -> list[str]:
        return []
