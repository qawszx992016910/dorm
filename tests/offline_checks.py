"""Offline checks: program calculations, Policy and Writer, without Gemini and without Google Sheets.

Uses an in-memory sheet (tests/fake_db.py) filled with the same simulated-summer data as seed_demo,
and a fixed summer forecast. One check temporarily edits a Skill number and restores it.

    python -m tests.offline_checks
"""
from __future__ import annotations

import datetime as dt
import sys

from agent import dorm, policy
from agent.config import SETTINGS
from agent.models import Assignment, WriteDraft, WriteOp
from agent.tools.dorm_tools import Writer
from tests.fake_db import FakeDB
from tests.seed_demo import seed

SUMMER = [34, 35, 35, 34, 33, 35, 36]
results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(("PASS " if ok else "FAIL ") + name + (f" - {detail}" if detail else ""))


def fresh_db() -> tuple[FakeDB, str, str]:
    db = FakeDB()
    a, b = seed(db, placeholder=True)
    return db, a, b


def assign(who: str, hours: float, kind: str = "ac_topup", exc: str | None = None) -> Assignment:
    return Assignment(kind=kind, task="冷氣卡儲值 400 元", assignee=who,
                      deadline=dorm.stamp(dorm.now() + dt.timedelta(hours=hours)), reason="test", exception_reason=exc)


def run() -> None:
    dorm.forecast = lambda: {"source": "測試用夏天天氣", "dates": [], "max_temps": SUMMER}
    db, A, B = fresh_db()

    # 1 supplies
    sup = {i["item"]: i for i in dorm.supplies(db)["items"]}
    check("物資：洗手乳 0.1 瓶 ÷ 每天 0.05 = 2 天，列為快用完",
          sup["洗手乳"]["days_left_estimate"] == 2 and sup["洗手乳"]["low"], str(sup["洗手乳"]))
    check("物資：沒有紀錄的品項會列出（防蚊液）", "防蚊液" in dorm.supplies(db)["not_recorded"])

    # 2 AC forecast
    ac = dorm.ac_status(db)
    check("冷氣卡：用過去 4 段回報校正，預估 1～3 天內歸零（remind 或 urgent）",
          ac["calibration"]["intervals"] >= 2 and 1 <= ac["days_left_estimate"] <= 3 and ac["urgency"] in ("remind", "urgent"),
          f"約 {ac['estimated_balance_now']} 元，{ac['days_left_estimate']} 天，{ac['urgency']}，校正 {ac['calibration']}")

    # 3 change the Skill number -> behaviour changes
    path = SETTINGS.skills_dir / "supplies-rules.md"
    original = path.read_text(encoding="utf-8")
    try:
        path.write_text(original.replace("ac_urgent_days: 1 ", "ac_urgent_days: 3 "), encoding="utf-8")
        changed = dorm.ac_status(db)["urgency"]
    finally:
        path.write_text(original, encoding="utf-8")
    check("改 Skill：ac_urgent_days 1 → 3，同樣資料變成 urgent（不用改程式）",
          changed == "urgent" and dorm.ac_status(db)["urgency"] == ac["urgency"], f"{ac['urgency']} → {changed}")

    # 4 fairness
    fair = dorm.fairness(db)
    pa = next(p for p in fair["people"] if p["name"] == A)
    check(f"公平：30 天內 {A} 出比較多且連續 2 次 → 建議 {B}",
          fair["suggested"] == B and pa["streak"] == 2,
          "; ".join(f"{p['name']} {p['paid']} 元 {p['trips']} 趟 連續 {p['streak']}" for p in fair["people"]))

    # 5-9 assignment policy
    v = policy.check_assignment(db, assign(A, 12), fair, ac, [])
    check(f"Policy：指派給 {A}（連續 2 次、非建議人選、沒寫理由）→ 退回",
          any("連續" in x for x in v) and any("exception_reason" in x for x in v), " / ".join(v))
    v = policy.check_assignment(db, assign(B, 12), fair, ac, [])
    check(f"Policy：指派給 {B}、期限 12 小時內 → 通過", not v, " / ".join(v))
    v = policy.check_assignment(db, assign(B, 24 * 4), fair, ac, [])
    check("Policy：期限晚於冷氣卡預估歸零時間 → 退回", any("歸零" in x for x in v), " / ".join(v))
    v = policy.check_assignment(db, assign(B, 12), dorm.fairness(db, [B]), ac, [B])
    check(f"Policy：{B} 這次已按「不方便」→ 不能再指派給他", any("不方便" in x for x in v), " / ".join(v))

    db2, _, _ = fresh_db()
    db2.append("不方便期間", [{"誰": B, "開始": dorm.today().isoformat(),
                               "結束": (dorm.today() + dt.timedelta(days=3)).isoformat(), "原因": "期末考", "登記時間": ""}])
    f2 = dorm.fairness(db2, until=dorm.today() + dt.timedelta(days=1))
    v_b = policy.check_assignment(db2, assign(B, 12), f2, ac, [])
    v_a = policy.check_assignment(db2, assign(A, 12), f2, ac, [])
    check(f"Policy：{B} 登記期末考 → 不能指派；{A} 雖連續 2 次但沒有別人 → 可以",
          any("期末考" in x for x in v_b) and not v_a and f2["suggested"] == A, f"{v_b} / {v_a}")

    # 10-14 write policy
    def draft(*ops: WriteOp) -> WriteDraft:
        return WriteDraft(ops=list(ops), summary="test")

    said = [f"我買了衛生紙跟泡麵 250，泡麵是我的"]
    v = policy.check_write(db, draft(WriteOp(op="add_expense", who=A, item="泡麵", qty=1, unit="包", amount=250,
                                             shared=False)), said)["violations"]
    check("Policy：私用品項（泡麵）不能進共用帳", any("私用" in x for x in v), " / ".join(v))
    v = policy.check_write(db, draft(WriteOp(op="add_expense", who=A, item="抽取式衛生紙", qty=6, unit="包", amount=129,
                                             shared=True)), said)["violations"]
    check("Policy：金額 129 不是使用者說的（他只說了 250）→ 不能自己拆，要問", any("不是使用者說過" in x for x in v), " / ".join(v))
    v = policy.check_write(db, draft(WriteOp(op="ac_report", who=B, balance=300)), ["冷氣卡剩 300"])["violations"]
    check("Policy：餘額 300 比上次 93 多、卻沒有儲值紀錄 → 不能自己推論，要問", any("儲值" in x for x in v), " / ".join(v))
    v = policy.check_write(db, draft(WriteOp(op="ac_report", who=A, balance=80),
                                     WriteOp(op="ac_report", who=B, balance=80)), ["剩 80"])["violations"]
    check("Policy：一份草稿涉及兩個人 → 退回（各自確認）", any("同一個人" in x for x in v), " / ".join(v))
    v = policy.check_write(db, draft(WriteOp(op="complete_assignment", who=B, assignment_id="A-demo1")), ["做完了"])["violations"]
    check("Policy：完成別人的（或已完成的）指派 → 退回", bool(v), " / ".join(v))

    # 15-16 Writer + read-back
    w = Writer(db)
    said = ["我儲了 400，現在 470"]
    d = draft(WriteOp(op="ac_topup", who=B, amount=400, balance=470))
    pv = policy.check_write(db, d, said)["violations"]
    out = w.execute(d, B)
    led = [r for r in dorm.ledger(db) if r["who"] == B and r["category"] == "冷氣卡" and r["date"] == dorm.today().isoformat()]
    ac2 = dorm.ac_status(db)
    check("Writer：儲值 → 冷氣卡紀錄＋自動記帳，讀回一致，預估重新計算",
          not pv and out["verified"] and len(led) == 1 and ac2["estimated_balance_now"] == 470 and ac2["urgency"] == "ok",
          f"{out['done']}；現在約 {ac2['estimated_balance_now']} 元，{ac2['days_left_estimate']} 天")
    said = ["我買了洗手乳 2 瓶 178"]
    d = draft(WriteOp(op="add_expense", who=B, item="洗手乳", qty=2, unit="瓶", amount=178, shared=True),
              WriteOp(op="add_supply", who=B, item="洗手乳", qty=2, unit="瓶"))
    pv = policy.check_write(db, d, said)["violations"]
    out = w.execute(d, B)
    soap = next(i for i in dorm.supplies(db)["items"] if i["item"] == "洗手乳")
    check("Writer：買洗手乳 → 帳本＋物資 0.1 → 2.1 瓶，讀回一致", not pv and out["verified"] and soap["qty"] == 2.1,
          f"{out['done']}")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    run()
    print(f"\n{sum(ok for _, ok, _ in results)}/{len(results)} passed")
    sys.exit(0 if all(ok for _, ok, _ in results) else 1)
