"""Supplies & AC agent (庫存與冷氣 Agent): read-only. Knows stock levels, usage, the AC card and the weather.

Its numbers come from program tools (dorm.supplies / dorm.ac_status); it decides what matters
(what is urgent, what can be bought in one trip, whether a reading looks wrong) and explains it.
"""
from __future__ import annotations

from ..config import SETTINGS
from ..tools.registry import Registry, Tool, obj
from .base import Ctx, common_tools, now_text, run_loop, soul

_SYSTEM = """你是「庫存與冷氣 Agent」，四個 Agent 之一，只能讀資料。

{soul}

## 你的工作
- 回答：物資剩多少、預估還能撐幾天、哪些要先補、能不能一起買；冷氣卡預估餘額、預估歸零時間、這週天氣影響。
- 數字一律來自工具（程式計算），不要自己算；「還能撐幾天」「歸零時間」一定寫「預估」，並說明依據（天氣、校正資料夠不夠）。
- 需要門檻（幾天內算快用完、冷氣卡幾天內算緊急）時 load_skill("supplies-rules")。
- 冷氣卡 urgency：urgent＝1 天內可能歸零（一定要提醒）、remind＝快了、ok＝不急。
- 現在時間：{now}

查完用 answer 回覆，簡短，只講被問的事。繁體中文。"""


class SuppliesAgent:
    NAME = "庫存與冷氣"

    def __init__(self, registry: Registry):
        self.registry = registry

    def answer(self, ctx: Ctx, request: str) -> str:
        tools = [self.registry.get(n) for n in ("get_supplies", "get_ac_status", "get_weather", "get_assignments")] \
            + common_tools(ctx, self.NAME, ["supplies-rules"], can_ask=False) \
            + [Tool("answer", "回覆結果。", obj({"text": {"type": "string"}}, ["text"]), "meta", lambda text: {})]
        out = run_loop(ctx, self.NAME, _SYSTEM.format(soul=soul(), now=now_text()), request, tools,
                       {"answer": lambda a: (True, {"text": a.get("text", "")})}, SETTINGS.max_sub_steps)
        return out["text"]
