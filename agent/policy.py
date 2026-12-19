"""Policy = rules that must never be broken, enforced by the program (not left to the LLM).

check_write       - a write draft (before it is shown to the person concerned)
check_assignment  - an assignment proposal (inside the Fairness checker)
"""
from __future__ import annotations

import datetime as dt
import re

from . import dorm

_NUM = re.compile(r"\d+(?:\.\d+)?")


def mentioned(value: float | None, texts: list[str]) -> bool:
    """Amounts and balances must come from what people said, never invented by the model."""
    if value is None:
        return False
    nums = {float(x) for t in texts for x in _NUM.findall(t.replace(",", ""))}
    return float(value) in nums


def check_write(db, draft, user_texts: list[str]) -> dict:
    v: list[str] = []
    w: list[str] = []
    mates = dorm.names(db)
    table = dorm.items_table()
    whos = {op.who for op in draft.ops}
    if not draft.ops:
        v.append("草稿是空的")
    if len(whos) > 1:
        v.append(f"一份草稿只能是同一個人的紀錄（現在有 {'、'.join(sorted(whos))}），每個人要自己確認，請分開")
    for who in whos:
        if who not in mates:
            v.append(f"「{who}」不是已登記的室友（目前：{'、'.join(mates) or '沒有'}）")

    recs = dorm.ac_records(db)
    last_balance = recs[-1]["balance"] if recs else None
    has_topup = any(op.op == "ac_topup" for op in draft.ops)
    ledger = dorm.ledger(db, 3)
    open_ids = {a["id"]: a for a in dorm.assignments(db, open_only=True)}

    for op in draft.ops:
        tag = f"{op.op}({op.item or ''})"
        if op.op == "add_expense":
            if op.shared is not True:
                v.append(f"{tag}：私用品項不能記進共用帳（放進 private_excluded）")
            if not op.item:
                v.append(f"{tag}：缺少品項")
            if op.amount is None or op.amount <= 0:
                v.append(f"{tag}：一定要有金額，不能自己填")
            elif not mentioned(op.amount, user_texts):
                v.append(f"{tag}：金額 {op.amount:g} 不是使用者說過的數字。共用與私用混在一起時要問使用者共用的部分多少錢，不能自己拆")
            dup = [r for r in ledger if r["date"] == dorm.today().isoformat() and r["who"] == op.who
                   and r["item"] == op.item and r["amount"] == op.amount]
            if dup:
                w.append(f"今天已經有一筆 {op.who} 的「{op.item} {op.amount:g} 元」，確認不是重複記帳")
        elif op.op in ("add_supply", "set_supply"):
            if not op.item:
                v.append(f"{tag}：缺少品項")
            if op.qty is None or (op.op == "add_supply" and op.qty <= 0) or op.qty < 0:
                v.append(f"{tag}：數量要大於 0（盤點時可以是 0）")
            info = table.get(op.item or "")
            if info and op.unit and op.unit != info["unit"]:
                v.append(f"{tag}：單位要用標準單位「{info['unit']}」（換算見 supplies-rules）")
            if op.item and not info:
                w.append(f"「{op.item}」不在共用物資清單，會當成新品項記錄")
        elif op.op == "ac_report":
            if op.balance is None or op.balance < 0:
                v.append(f"{tag}：缺少讀卡機上的餘額")
            elif not mentioned(op.balance, user_texts):
                v.append(f"{tag}：餘額 {op.balance:g} 不是使用者說過的數字")
            elif last_balance is not None and op.balance > last_balance + 0.5 and not has_topup:
                v.append(f"{tag}：餘額 {op.balance:g} 比上次紀錄 {last_balance:g} 還多，卻沒有儲值紀錄。"
                         "不能自己推論，要問使用者是不是有人儲值過、儲了多少")
        elif op.op == "ac_topup":
            if op.amount is None or op.amount <= 0 or not mentioned(op.amount, user_texts):
                v.append(f"{tag}：儲值金額要是使用者說的數字")
            if op.balance is None or not mentioned(op.balance, user_texts):
                v.append(f"{tag}：要問儲值後讀卡機顯示的餘額")
            elif op.amount and op.balance + 0.5 < op.amount:
                v.append(f"{tag}：儲值後餘額 {op.balance:g} 比儲值金額 {op.amount:g} 還少，請再確認")
        elif op.op == "add_unavailable":
            a, b = dorm.parse_date(op.start or ""), dorm.parse_date(op.end or "")
            if not a or not b:
                v.append(f"{tag}：開始、結束日期要是 YYYY-MM-DD")
            elif b < a:
                v.append(f"{tag}：結束日期早於開始日期")
            elif b < dorm.today():
                v.append(f"{tag}：這段期間已經過去了")
        elif op.op == "complete_assignment":
            a = open_ids.get(op.assignment_id or "")
            if a is None:
                v.append(f"{tag}：找不到未完成的指派 {op.assignment_id}")
            elif a["assignee"] != op.who:
                v.append(f"{tag}：指派 {a['id']} 是給 {a['assignee']} 的，不是 {op.who}")
    return {"violations": v, "warnings": w}


def check_assignment(db, a, fair: dict, ac: dict, refused: list[str]) -> list[str]:
    v: list[str] = []
    mates = dorm.names(db)
    if a.assignee not in mates:
        return [f"「{a.assignee}」不是已登記的室友（目前：{'、'.join(mates)}）"]
    deadline = dorm.parse_time(a.deadline)
    if deadline is None:
        v.append("期限格式要是 YYYY-MM-DD HH:MM")
    elif deadline < dorm.now():
        v.append("期限已經過了")
    if a.assignee in refused:
        v.append(f"{a.assignee} 這次已經按過「不方便」，不能再指派給他")
    end = deadline.date() if deadline else dorm.today()
    for u in dorm.unavailable(db, dorm.today(), end):
        if u["who"] == a.assignee:
            v.append(f"{a.assignee} 登記了 {u['start']}～{u['end']} 不方便（{u['reason']}），期限內不能指派給他")
    person = next((p for p in fair["people"] if p["name"] == a.assignee), None)
    others = [p for p in fair["people"] if p["name"] != a.assignee and p["available"]]
    if person and person["streak"] >= fair["max_consecutive"] and others:
        v.append(f"{a.assignee} 已經連續 {person['streak']} 次，超過上限 {fair['max_consecutive']} 次")
    if fair["suggested"] and a.assignee != fair["suggested"] and not (a.exception_reason or "").strip():
        v.append(f"程式依公平規則建議的是 {fair['suggested']}；要指派別人，必須在 exception_reason 寫出理由")
    if a.kind == "ac_topup" and ac.get("known") and deadline is not None:
        zero = dorm.parse_time(ac["zero_time_estimate"])
        if ac["urgency"] in ("urgent", "remind") and zero and deadline > zero - dt.timedelta(hours=6):
            v.append(f"冷氣卡預估 {ac['zero_time_estimate']} 歸零，期限要至少提早 6 小時")
    return v
