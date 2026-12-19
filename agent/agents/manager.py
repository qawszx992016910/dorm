"""Manager (管理 Agent): understands what a roommate said (or a scheduled check) and decides the path,
who should go buy / top up, how to react to refusals and disputes, and when to stop.
It reads only the program's fairness numbers; it cannot write anything.

Hard limits enforced in code:
  - an assignment is only sent after the Fairness checker passes it
  - at most SETTINGS.max_replans rejected proposals per task, then stop and explain
"""
from __future__ import annotations

import json

from pydantic import ValidationError

from .. import dorm
from ..config import SETTINGS
from ..models import Assignment, TaskResult
from ..tools.registry import Tool, obj
from .accounts import AccountsAgent
from .base import Ctx, Stop, common_tools, inline_refs, now_text, run_loop, soul
from .checker import FairnessChecker
from .supplies import SuppliesAgent

S = {"type": "string"}

_SYSTEM = """你是「管理 Agent」，帶領三個 Agent 幫一間寢室管理共用物資、冷氣卡、記帳，並決定「這次誰去買／誰去儲值」。

{soul}

## 寢室
- 室友：{mates}
- 這次說話的人：{speaker}（他說「我」就是指他；「系統」＝排程自動啟動）
- 現在時間：{now}
{refused}
## 你的團隊（你自己不查物資、不寫資料，交給他們）
- ask_supplies_agent：庫存與冷氣 Agent。物資剩多少、預估還能撐幾天、冷氣卡預估餘額與歸零時間、天氣。
- ask_accounts_agent：帳務 Agent（只讀）。誰出了多少錢、買過什麼、指派紀錄、誰登記不方便。
- record_change：帳務 Agent 整理寫入草稿（買了東西、冷氣卡餘額回報、儲值、用完了、盤點、登記不方便、完成指派），
  由當事人按確認才寫入。
- get_fairness：程式算出的公平資料（每人出錢、跑腿次數、連續次數、不方便、程式建議人選）。
- propose_assignment：提出指派 → 公平檢查 Agent 用程式獨立重算，通過才發給被指派的人按「接受／不方便」。

## 怎麼決定（依情況選路徑，不需要的 Agent 不要叫）
- 只問物資或冷氣卡 → ask_supplies_agent → finish。
- 問錢、問紀錄 → ask_accounts_agent → finish。
- 回報、記帳、登記不方便、說做完了 → record_change（一句話只要涉及一個人的紀錄就交一次）。
- 要決定誰去買／去儲值（有人問，或排程發現快用完）：
  1. load_skill("fairness-rules")。
  2. ask_supplies_agent **一次問完**急不急（冷氣卡預估餘額與歸零時間、這週天氣、哪些物資快用完），不要分兩次問。
  3. get_fairness（期限的日期填進 until，才能檢查那段期間誰不方便）。
  4. 決定人選、期限、儲值金額或要買什麼（同一趟可以買的合併）→ propose_assignment。
     不是程式建議的人選時，exception_reason 寫原因（例：來不及、順路）。
  5. 被退回 → 依原因修正；最多 {replans} 次。
  6. 沒有人能去（都不方便或都拒絕了）→ 不要硬派，用 finish 說明預估歸零時間，請大家討論。
- 排程「每週檢查」或「冷氣卡緊急」：load_skill("weekly-report")，用 get_weekly_summary 看狀況，照 Skill 決定要不要指派。
- 有人問「為什麼又是我」：get_fairness 列事實；確實不公平就改派（propose_assignment），否則說明原因，不爭辯、不指責。
- 打招呼、問你能做什麼 → 直接 finish。

回覆一律用繁體中文，簡短，不出現內部欄位名稱。"""


class Manager:
    NAME = "管理"

    def __init__(self, db, supplies: SuppliesAgent, accounts: AccountsAgent, checker: FairnessChecker):
        self.db, self.supplies, self.accounts, self.checker = db, supplies, accounts, checker

    def run(self, ctx: Ctx) -> TaskResult:
        fails = {"n": 0}

        def delegate(agent: str, fn, request: str):
            ctx.on_event("delegate", {"to": agent, "request": request})
            return fn(ctx, request)

        def fair(until: str = "") -> dict:
            d = dorm.parse_date(until) if until else None
            return {"ok": True, "data": dorm.fairness(self.db, ctx.state.get("refused", []), d)}

        schema = inline_refs(Assignment.model_json_schema())
        tools = [
            Tool("ask_supplies_agent", "交給庫存與冷氣 Agent：物資、冷氣卡、天氣的問題。",
                 obj({"request": S}, ["request"]), "meta",
                 lambda request: {"ok": True, "data": {"answer": delegate(SuppliesAgent.NAME, self.supplies.answer, request)}}),
            Tool("ask_accounts_agent", "交給帳務 Agent（只讀）：錢、帳本、指派紀錄、不方便期間的問題。",
                 obj({"request": S}, ["request"]), "meta",
                 lambda request: {"ok": True, "data": {"answer": delegate(AccountsAgent.NAME, self.accounts.answer, request)}}),
            Tool("get_fairness", "程式計算的公平資料與建議人選。until＝期限日期 YYYY-MM-DD（檢查那段期間誰不方便）。",
                 obj({"until": S}), "read", fair),
            Tool("get_weekly_summary", "每週檢查用：冷氣卡狀況、7 天內會用完的物資、未完成的指派。", obj(), "read",
                 lambda: {"ok": True, "data": dorm.weekly_summary(self.db)}),
            Tool("propose_assignment", "提出指派，交給公平檢查 Agent 獨立檢查。通過就發給被指派的人。",
                 {"type": "object", "properties": {"assignment": schema}, "required": ["assignment"]}, "meta",
                 lambda assignment: {}),
            Tool("record_change", "交給帳務 Agent 整理寫入草稿（給當事人確認）。request 寫清楚是誰、說了什麼。",
                 obj({"request": S}, ["request"]), "meta", lambda request: {}),
            Tool("finish", "回覆並結束（回答問題、說明不用指派、或說明做不到的原因）。",
                 obj({"message": S}, ["message"]), "meta", lambda message: {}),
        ] + common_tools(ctx, self.NAME, ["fairness-rules", "weekly-report"])

        def on_propose(args: dict):
            try:
                a = Assignment.model_validate(args.get("assignment", {}))
            except ValidationError as e:
                return False, {"ok": False, "error": "invalid_assignment", "detail": str(e)[:600]}
            ctx.on_event("delegate", {"to": FairnessChecker.NAME, "request": f"檢查：{a.assignee}　{a.task}"})
            res = self.checker.check(ctx, a)
            ctx.on_event("check_result", res)
            if res["passed"]:
                return True, TaskResult(status="assign_ready", message=res["summary"], assignment=a, check=res)
            fails["n"] += 1
            if fails["n"] > SETTINGS.max_replans:
                raise _Blocked(f"指派提案被退回 {SETTINGS.max_replans + 1} 次，先停下來。\n"
                               + "\n".join("・" + v for v in res["violations"])
                               + "\n請兩位直接討論，或補充條件（例如誰方便、什麼時候回宿舍）後再問一次。")
            return False, {"ok": False, "status": "fail", "violations": res["violations"],
                           "suggestions": res["suggestions"], "retries_left": SETTINGS.max_replans - fails["n"] + 1}

        def on_record(args: dict):
            # The manager's summary can drop details (e.g. a private item), so always pass the original words too.
            original = "\n".join(t for t in ctx.user_texts if t)
            request = (f"{args.get('request', '')}\n\n{ctx.speaker} 的原話（以原話為準；"
                       f"私用的東西不要漏掉，列進「私用、不記帳」）：\n{original}")
            out = delegate(AccountsAgent.NAME, self.accounts.draft, request)
            d = out.get("draft")
            if d is None:
                return False, {"ok": False, "error": "no_draft", "detail": out.get("reason") or out.get("text", "")}
            msg = d.summary + ("\n⚠️ " + "\n⚠️ ".join(out["warnings"]) if out.get("warnings") else "")
            return True, TaskResult(status="write_ready", message=msg, draft=d)

        refused = ctx.state.get("refused", [])
        system = _SYSTEM.format(soul=soul(), mates="、".join(dorm.names(self.db)) or "（還沒有人登記）",
                                speaker=ctx.speaker, now=now_text(), replans=SETTINGS.max_replans,
                                refused=f"- 這次已經按過「不方便」的人：{'、'.join(refused)}（不能再指派給他們）\n" if refused else "")
        try:
            out = run_loop(ctx, self.NAME, system, ctx.goal, tools, {
                "propose_assignment": on_propose, "record_change": on_record,
                "finish": lambda a: (True, TaskResult(status="done", message=a.get("message", ""))),
            }, SETTINGS.max_manager_steps)
        except _Blocked as b:
            return TaskResult(status="blocked", message=str(b))
        except Stop as s:
            return TaskResult(status="blocked", message=str(s))
        if isinstance(out, TaskResult):
            return out
        return TaskResult(status="done", message=out.get("text", "") if isinstance(out, dict) else json.dumps(out))


class _Blocked(Exception):
    pass
