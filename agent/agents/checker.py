"""Fairness checker (公平檢查 Agent): independent review of an assignment proposal.

It does NOT use the Manager's numbers. The program recomputes who paid how much, trips, streaks,
unavailable periods and the AC forecast from Sheets; Policy decides pass/fail; the LLM (one call)
explains the result to the people involved.
"""
from __future__ import annotations

import json

from .. import dorm, policy
from ..models import Assignment
from ..tools.registry import Tool, obj
from .base import Ctx, now_text, run_loop, soul

_SYSTEM = """你是「公平檢查 Agent」，四個 Agent 之一。

{soul}

## 你的工作
- 你不採信管理 Agent 的說法。下面的數字是程式從 Google Sheets 重新計算的，以它為準。
- 「規則檢查結果」是程式判定的；有違規就一定不通過，你不能改變判定。
- 不通過：說明問題，給**具體修正建議**（改派誰、期限改到什麼時候）。
- 通過：用一兩句話說明為什麼這樣算公平（引用金額、次數），給被指派的人看，語氣平和。
- 公平標準（fairness-rules Skill）：
{skill}
- 現在時間：{now}
用 report 回覆，繁體中文。"""


class FairnessChecker:
    NAME = "公平檢查"

    def __init__(self, db):
        self.db = db

    def check(self, ctx: Ctx, a: Assignment) -> dict:
        refused = ctx.state.get("refused", [])
        deadline = dorm.parse_time(a.deadline)
        fair = dorm.fairness(self.db, refused, deadline.date() if deadline else None)
        ac = dorm.ac_status(self.db)
        violations = policy.check_assignment(self.db, a, fair, ac, refused)
        ctx.store.log_step(ctx.task_id, self.NAME, "compute", "check_assignment", a.model_dump(),
                           {"fairness": fair, "ac": ac, "violations": violations}, not violations, 0)
        skill = ctx.skills.load("fairness-rules")["data"]["content"]
        ctx.on_event("skill", {"agent": self.NAME, "name": "fairness-rules"})
        msg = ("## 指派提案\n" + json.dumps(a.model_dump(), ensure_ascii=False, indent=1)
               + "\n\n## 程式計算：公平\n" + json.dumps(fair, ensure_ascii=False, indent=1)
               + ("\n\n## 程式計算：冷氣卡\n" + json.dumps(ac, ensure_ascii=False, indent=1) if a.kind == "ac_topup" else "")
               + "\n\n## 規則檢查結果\n" + ("\n".join("- " + v for v in violations) if violations else "全部通過"))
        tools = [Tool("report", "回報檢查結果。", obj({
            "summary": {"type": "string", "description": "一兩句話總結（通過時寫給被指派的人看）"},
            "suggestions": {"type": "array", "items": {"type": "string"}, "description": "不通過時的具體修正建議"},
            "concerns": {"type": "array", "items": {"type": "string"}, "description": "不影響通過、但值得提醒的事"},
        }, ["summary"]), "meta", lambda **_: {})]
        out = run_loop(ctx, self.NAME, _SYSTEM.format(soul=soul(), skill=skill, now=now_text()), msg, tools,
                       {"report": lambda r: (True, r)}, 2)
        report = out if "summary" in out else {"summary": out.get("text", "")}
        return {"passed": not violations, "violations": violations, "fairness": fair,
                "ac": ac if a.kind == "ac_topup" else None, "summary": report.get("summary", ""),
                "suggestions": report.get("suggestions") or [], "concerns": report.get("concerns") or []}
