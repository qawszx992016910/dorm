"""Read tools (registered for the agents) and Writer (program only, runs after the person concerned confirms).

Agents never write. Writer applies a confirmed WriteDraft or an assignment and then reads the
sheet back to verify every change.
"""
from __future__ import annotations

import time

from .. import dorm
from ..models import Assignment, WriteDraft
from .registry import Registry, Tool, obj


def _ok(data) -> dict:
    return {"ok": True, "data": data}


class DormTools:
    def __init__(self, db):
        self.db = db

    def register(self, reg: Registry) -> None:
        db = self.db
        I = {"type": "integer"}
        reg.add(Tool("get_supplies", "物資現在的數量、每天大約用量、預估還能撐幾天（程式計算）。", obj(), "read",
                     lambda: _ok(dorm.supplies(db))))
        reg.add(Tool("get_ac_status", "冷氣卡：最後一次回報、預估現在餘額、預估歸零時間、未來每天預估花費、急不急（程式依天氣計算）。",
                     obj(), "read", lambda: _ok(dorm.ac_status(db))))
        reg.add(Tool("get_weather", "宿舍所在地未來 7 天每日最高溫。", obj(), "read", lambda: _ok(dorm.forecast())))
        reg.add(Tool("get_spending", "最近 N 天每個人為寢室出了多少錢（物資、冷氣卡），以及最近 10 筆帳（程式加總）。",
                     obj({"days": I}), "read", lambda days=30: _ok(dorm.spending(db, int(days)))))
        reg.add(Tool("get_assignments", "指派紀錄（誰去買／儲值、狀態）。open_only=true 只看還沒完成的。",
                     obj({"open_only": {"type": "boolean"}}), "read",
                     lambda open_only=False: _ok(dorm.assignments(db, bool(open_only)))))
        reg.add(Tool("get_unavailable", "室友登記的「不方便」期間（今天以後）。", obj(), "read",
                     lambda: _ok(dorm.unavailable(db))))
        reg.add(Tool("get_weekly_summary", "每週檢查用：冷氣卡狀況、7 天內會用完的物資、未完成的指派。", obj(), "read",
                     lambda: _ok(dorm.weekly_summary(db))))


class Writer:
    """Applies confirmed changes and reads them back."""

    def __init__(self, db):
        self.db = db

    # ── write draft (after the person concerned presses 確認) ──
    def execute(self, draft: WriteDraft, confirmer: str) -> dict:
        db, t = self.db, dorm.now()
        st, today = dorm.stamp(t), t.date().isoformat()
        base = t.strftime("L%y%m%d%H%M")
        temp = dorm.today_max_temp()
        done: list[str] = []
        ledger_rows, ac_rows, unav_rows, moves = [], [], [], []
        supply_rows = {r["品項"]: r for r in db.fresh("物資")}
        table = dorm.items_table()
        expected_supply: dict[str, float] = {}
        new_supply: dict[str, dict] = {}
        completes: list[str] = []

        def cur(item: str) -> float:
            if item in expected_supply:
                return expected_supply[item]
            if item in new_supply:
                return dorm.num(new_supply[item]["數量"])
            return dorm.num(supply_rows[item]["數量"]) if item in supply_rows else 0.0

        for i, op in enumerate(draft.ops):
            if op.op == "add_expense":
                ledger_rows.append({"編號": f"{base}-{i + 1}", "日期": today, "誰付": op.who, "品項": op.item,
                                    "數量": op.qty or "", "單位": op.unit or "", "金額": op.amount, "類別": "物資",
                                    "確認者": confirmer})
                done.append(f"帳本：{op.who} 付 {op.item} {op.amount:g} 元")
            elif op.op in ("add_supply", "set_supply"):
                old = cur(op.item)
                q = round(old + op.qty, 4) if op.op == "add_supply" else round(op.qty, 4)
                unit = op.unit or table.get(op.item, {}).get("unit", "")
                if op.item in supply_rows:
                    expected_supply[op.item] = q
                    supply_rows[op.item].update({"數量": q, "更新時間": st, "更新者": op.who})
                else:
                    new_supply[op.item] = {"品項": op.item, "數量": q, "單位": unit, "更新時間": st, "更新者": op.who}
                moves.append({"時間": st, "品項": op.item, "變化": f"{q - old:+g}",
                              "原因": "購買" if op.op == "add_supply" else ("用完" if q == 0 else "盤點"), "誰": op.who})
                done.append(f"物資：{op.item} {old:g} → {q:g}{unit}")
            elif op.op == "ac_report":
                ac_rows.append({"時間": st, "類型": "餘額回報", "金額": "", "餘額": op.balance, "誰": op.who,
                                "當天最高溫": temp if temp is not None else ""})
                done.append(f"冷氣卡：{op.who} 回報餘額 {op.balance:g} 元")
            elif op.op == "ac_topup":
                ac_rows.append({"時間": st, "類型": "儲值", "金額": op.amount, "餘額": op.balance, "誰": op.who,
                                "當天最高溫": temp if temp is not None else ""})
                ledger_rows.append({"編號": f"{base}-{i + 1}", "日期": today, "誰付": op.who, "品項": "冷氣卡儲值",
                                    "數量": 1, "單位": "次", "金額": op.amount, "類別": "冷氣卡", "確認者": confirmer})
                done.append(f"冷氣卡：{op.who} 儲值 {op.amount:g} 元，餘額 {op.balance:g} 元（已記帳）")
            elif op.op == "add_unavailable":
                unav_rows.append({"誰": op.who, "開始": op.start, "結束": op.end, "原因": op.reason or "", "登記時間": st})
                done.append(f"不方便：{op.who} {op.start}～{op.end}（{op.reason or '未說明'}）")
            elif op.op == "complete_assignment":
                completes.append(op.assignment_id)
                done.append(f"指派 {op.assignment_id} 標記完成")

        # apply
        for item in expected_supply:
            db.update_row("物資", supply_rows[item]["_row"], supply_rows[item])
        if new_supply:
            db.append("物資", list(new_supply.values()))
        if moves:
            db.append("物資異動", moves)
        if ledger_rows:
            db.append("帳本", ledger_rows)
        if ac_rows:
            db.append("冷氣卡", ac_rows)
        if unav_rows:
            db.append("不方便期間", unav_rows)
        for aid in completes:
            self._set_status(aid, "完成", f"{confirmer} 確認完成")

        # read back
        time.sleep(0.5)
        problems = []
        back = {r["品項"]: dorm.num(r["數量"]) for r in db.fresh("物資")}
        for item, q in {**expected_supply, **{k: dorm.num(v["數量"]) for k, v in new_supply.items()}}.items():
            if item not in back or abs(back[item] - q) > 1e-6:
                problems.append(f"物資「{item}」預期 {q:g}，讀回 {back.get(item)}")
        if ledger_rows:
            ids = {r["編號"] for r in db.fresh("帳本")}
            problems += [f"帳本 {r['編號']} 讀回找不到" for r in ledger_rows if r["編號"] not in ids]
        if ac_rows:
            have = {(r["時間"], r["類型"], r["誰"]) for r in db.fresh("冷氣卡")}
            problems += [f"冷氣卡紀錄（{r['類型']}）讀回找不到" for r in ac_rows if (r["時間"], r["類型"], r["誰"]) not in have]
        if unav_rows:
            have = {(r["誰"], r["開始"], r["結束"]) for r in db.fresh("不方便期間")}
            problems += [f"不方便期間 {r['誰']} 讀回找不到" for r in unav_rows if (r["誰"], r["開始"], r["結束"]) not in have]
        if completes:
            st_back = {r["編號"]: r["狀態"] for r in db.fresh("指派")}
            problems += [f"指派 {aid} 讀回狀態是 {st_back.get(aid)}" for aid in completes if st_back.get(aid) != "完成"]
        return {"ok": not problems, "verified": not problems, "done": done, "problems": problems}

    # ── assignments ──
    def save_assignment(self, a: Assignment) -> dict:
        t = dorm.now()
        aid = t.strftime("A%m%d%H%M")
        existing = {r["編號"] for r in self.db.fresh("指派")}
        n = 1
        while aid in existing:
            n += 1
            aid = t.strftime("A%m%d%H%M") + f"-{n}"
        self.db.append("指派", [{"編號": aid, "事項": a.task, "類型": "冷氣卡儲值" if a.kind == "ac_topup" else "買物資",
                                 "指派給": a.assignee, "理由": a.reason, "期限": a.deadline, "狀態": "待回覆",
                                 "備註": a.exception_reason or "", "建立時間": dorm.stamp(t), "更新時間": dorm.stamp(t)}])
        time.sleep(0.5)
        ok_ = any(r["編號"] == aid for r in self.db.fresh("指派"))
        return {"ok": ok_, "verified": ok_, "id": aid, "problems": [] if ok_ else [f"指派 {aid} 讀回找不到"]}

    def _set_status(self, aid: str, status: str, note: str = "") -> None:
        for r in self.db.fresh("指派"):
            if r["編號"] == aid:
                r["狀態"], r["更新時間"] = status, dorm.stamp()
                if note:
                    r["備註"] = (r["備註"] + "；" if r["備註"] else "") + note
                self.db.update_row("指派", r["_row"], r)
                return

    def set_assignment_status(self, aid: str, status: str, note: str = "") -> dict:
        self._set_status(aid, status, note)
        time.sleep(0.5)
        got = next((r["狀態"] for r in self.db.fresh("指派") if r["編號"] == aid), None)
        return {"ok": got == status, "verified": got == status,
                "problems": [] if got == status else [f"指派 {aid} 讀回狀態是 {got}"]}

    def join(self, discord_id: str, name: str) -> dict:
        rows = self.db.fresh("室友")
        if any(r["名稱"] == name and r["Discord ID"] != str(discord_id) for r in rows):
            return {"ok": False, "error": f"名稱「{name}」已經有人用了，請換一個"}
        mine = next((r for r in rows if r["Discord ID"] == str(discord_id)), None)
        if mine:
            mine["名稱"] = name
            self.db.update_row("室友", mine["_row"], mine)
        else:
            self.db.append("室友", [{"Discord ID": str(discord_id), "名稱": name, "加入日期": dorm.today().isoformat()}])
        time.sleep(0.5)
        ok_ = any(r["Discord ID"] == str(discord_id) and r["名稱"] == name for r in self.db.fresh("室友"))
        return {"ok": ok_, "updated": bool(mine)}
