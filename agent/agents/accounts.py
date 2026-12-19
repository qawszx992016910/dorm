"""Accounts agent (帳務 Agent): the ONLY agent that proposes writes.

answer(request) - read-only questions about money, records, assignments, unavailable periods
draft(request)  - turn what a roommate said into a WriteDraft. Policy checks it; the person concerned
                  presses 確認; then Writer applies it and reads it back.
"""
from __future__ import annotations

from pydantic import ValidationError

from .. import dorm, policy
from ..config import SETTINGS
from ..models import WriteDraft
from ..tools.registry import Registry, Tool, obj
from .base import Ctx, common_tools, inline_refs, now_text, run_loop, soul

_SYSTEM = """你是「帳務 Agent」，四個 Agent 之一。

{soul}

## 寢室
- 室友：{mates}
- 這次說話的人：{speaker}（他說「我」就是指他）
- 現在時間：{now}

## 你的工作
- 你管帳本、物資數量紀錄、冷氣卡紀錄、不方便期間、指派紀錄。
- 你是唯一負責寫入的 Agent，但**不能直接寫**：只能用 submit_draft 提出草稿，由程式檢查規則、當事人按確認後，程式才寫入並讀回。
- 金額加總一律用工具，不要自己算。

{mode}

回覆一律用繁體中文。"""

_ANSWER_MODE = """## 這次的任務：回答問題（只讀）
查完用 answer 回覆，簡短，數字要來自工具結果。"""

_DRAFT_MODE = """## 這次的任務：整理成寫入草稿
1. load_skill("supplies-rules")（共用物資清單、標準單位、冷氣卡怎麼記）。
2. 把這句話拆成：共用物資、私用（不記帳，放 private_excluded）、冷氣卡、不方便期間、完成指派。
3. **金額與餘額只能用當事人說的數字**。共用和私用的錢混在一起、沒說金額、儲值沒說儲完的餘額 → ask_user 問，不要自己算或猜。
4. 每個 op 的 who 是當事人；**一份草稿只能有一個人**。
5. 寫法：
   - 買了共用物資：add_expense（shared=true，金額＝該品項總價，數量與標準單位）＋ add_supply（增加的數量，標準單位）。
   - 用完了：set_supply qty=0；盤點「還剩幾個」：set_supply。
   - 冷氣卡讀卡機餘額：ac_report（balance）。
   - 冷氣卡儲值：ac_topup（amount＝儲值金額，balance＝儲完讀卡機顯示的餘額）；程式會自動記帳，不要另外 add_expense。
   - 這段時間不方便（考試、回家）：add_unavailable（start、end 用 YYYY-MM-DD；日期不清楚就問）。
   - 如果 get_assignments(open_only=true) 有指派給這個人、而這次就是在完成那件事，加 complete_assignment。
6. submit_draft 被退回時，照退回原因修正（需要問人就 ask_user）再送。"""


class AccountsAgent:
    NAME = "帳務"

    def __init__(self, registry: Registry, db):
        self.registry, self.db = registry, db

    def _reads(self, names: list[str]) -> list[Tool]:
        return [self.registry.get(n) for n in names if self.registry.get(n)]

    def _system(self, ctx: Ctx, mode: str) -> str:
        return _SYSTEM.format(soul=soul(), mates="、".join(dorm.names(self.db)) or "（還沒有人登記）",
                              speaker=ctx.speaker, now=now_text(), mode=mode)

    def answer(self, ctx: Ctx, request: str) -> str:
        tools = self._reads(["get_spending", "get_assignments", "get_unavailable"]) \
            + common_tools(ctx, self.NAME, ["fairness-rules"], can_ask=False) \
            + [Tool("answer", "回覆結果。", obj({"text": {"type": "string"}}, ["text"]), "meta", lambda text: {})]
        out = run_loop(ctx, self.NAME, self._system(ctx, _ANSWER_MODE), request, tools,
                       {"answer": lambda a: (True, {"text": a.get("text", "")})}, SETTINGS.max_sub_steps)
        return out["text"]

    def draft(self, ctx: Ctx, request: str) -> dict:
        schema = inline_refs(WriteDraft.model_json_schema())
        tools = self._reads(["get_supplies", "get_ac_status", "get_assignments"]) \
            + common_tools(ctx, self.NAME, ["supplies-rules"]) \
            + [Tool("submit_draft", "提出寫入草稿（送程式檢查，再給當事人確認）。",
                    {"type": "object", "properties": {"draft": schema}, "required": ["draft"]}, "meta", lambda draft: {}),
               Tool("cannot_do", "無法整理成草稿（例如對方說不記了）時說明原因。",
                    obj({"reason": {"type": "string"}}, ["reason"]), "meta", lambda reason: {})]

        def submit(args: dict):
            try:
                d = WriteDraft.model_validate(args.get("draft", {}))
            except ValidationError as e:
                return False, {"ok": False, "error": "invalid_draft", "detail": str(e)[:600]}
            res = policy.check_write(self.db, d, ctx.user_texts)
            if res["violations"]:
                ctx.on_event("policy_reject", {"agent": self.NAME, "violations": res["violations"]})
                return False, {"ok": False, "error": "policy_violation", "violations": res["violations"]}
            return True, {"draft": d, "warnings": res["warnings"]}

        return run_loop(ctx, self.NAME, self._system(ctx, _DRAFT_MODE), request, tools,
                        {"submit_draft": submit,
                         "cannot_do": lambda a: (True, {"draft": None, "reason": a.get("reason", "")})},
                        SETTINGS.max_sub_steps + 4)
