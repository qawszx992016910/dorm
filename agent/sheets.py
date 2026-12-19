"""Google Sheets = the data store. One worksheet per table, first row = headers.

Every write is followed by a read-back (see tools/dorm_tools.Writer), so the bot can say
"written and confirmed" instead of trusting the API reply.
"""
from __future__ import annotations

import threading
import time
from typing import Any

import gspread

TABLES: dict[str, list[str]] = {
    "室友": ["Discord ID", "名稱", "加入日期"],
    "不方便期間": ["誰", "開始", "結束", "原因", "登記時間"],
    "物資": ["品項", "數量", "單位", "更新時間", "更新者"],
    "物資異動": ["時間", "品項", "變化", "原因", "誰"],
    "帳本": ["編號", "日期", "誰付", "品項", "數量", "單位", "金額", "類別", "確認者"],
    "冷氣卡": ["時間", "類型", "金額", "餘額", "誰", "當天最高溫"],
    "指派": ["編號", "事項", "類型", "指派給", "理由", "期限", "狀態", "備註", "建立時間", "更新時間"],
}


class SheetsDB:
    def __init__(self, service_account_file: str, sheet_id: str):
        self.gc = gspread.service_account(filename=service_account_file)
        self.sh = self.gc.open_by_key(sheet_id)
        self._ws: dict[str, gspread.Worksheet] = {}
        self._cache: dict[str, tuple[float, list[dict]]] = {}
        self._lock = threading.RLock()

    # ── setup ──
    def ensure_tables(self) -> list[str]:
        """Create missing worksheets with headers. Returns the names it created."""
        created = []
        with self._lock:
            existing = {ws.title: ws for ws in self.sh.worksheets()}
            for name, headers in TABLES.items():
                ws = existing.get(name)
                if ws is None:
                    ws = self.sh.add_worksheet(title=name, rows=300, cols=len(headers))
                    ws.update([headers], "A1")
                    ws.freeze(rows=1)
                    created.append(name)
                elif ws.row_values(1) != headers:
                    ws.update([headers], "A1")
                self._ws[name] = ws
            default = existing.get("工作表1") or existing.get("Sheet1")
            if default is not None and len(self.sh.worksheets()) > 1:
                try:
                    self.sh.del_worksheet(default)
                except gspread.exceptions.APIError:
                    pass
        return created

    def ws(self, table: str) -> gspread.Worksheet:
        if table not in self._ws:
            self._ws[table] = self.sh.worksheet(table)
        return self._ws[table]

    # ── read ──
    def rows(self, table: str, max_age: float = 5.0) -> list[dict[str, Any]]:
        """All rows as dicts (header -> value). Cached for a few seconds to save API calls."""
        with self._lock:
            hit = self._cache.get(table)
            if hit and time.time() - hit[0] < max_age:
                return [dict(r) for r in hit[1]]
            values = self.ws(table).get_all_values()
            headers = TABLES[table]
            out = []
            for i, row in enumerate(values[1:], start=2):
                if not any(c.strip() for c in row):
                    continue
                rec = {h: (row[j] if j < len(row) else "") for j, h in enumerate(headers)}
                rec["_row"] = i
                out.append(rec)
            self._cache[table] = (time.time(), out)
            return [dict(r) for r in out]

    def fresh(self, table: str) -> list[dict[str, Any]]:
        return self.rows(table, max_age=0)

    # ── write ──
    def _invalidate(self, table: str) -> None:
        self._cache.pop(table, None)

    def append(self, table: str, records: list[dict[str, Any]]) -> None:
        headers = TABLES[table]
        with self._lock:
            self.ws(table).append_rows([[_cell(r.get(h, "")) for h in headers] for r in records],
                                       value_input_option="RAW")
            self._invalidate(table)

    def update_row(self, table: str, row: int, record: dict[str, Any]) -> None:
        headers = TABLES[table]
        with self._lock:
            self.ws(table).update([[_cell(record.get(h, "")) for h in headers]], f"A{row}",
                                  value_input_option="RAW")
            self._invalidate(table)

    def clear(self, table: str) -> None:
        """Delete every data row (keeps the header). Used by the demo seeder only."""
        with self._lock:
            ws = self.ws(table)
            n = len(ws.get_all_values())
            if n > 1:
                ws.delete_rows(2, n)
            self._invalidate(table)


def _cell(v: Any) -> str:
    if isinstance(v, float):
        return f"{v:g}"
    return "" if v is None else str(v)
