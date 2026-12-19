"""Generic agent loop shared by the agents: observe -> decide -> call a tool -> repeat.

Each agent = its own system prompt + its own tool list. The loop ends when the agent calls one
of its `final` tools (or answers in plain text). Every step is written to the SQLite log.
"""
from __future__ import annotations

import datetime as dt
import time
from typing import Any, Callable

from google.genai import types

from ..config import SETTINGS
from ..llm import LLM, AllModelsExhausted, BudgetExceeded
from ..skills import Skills
from ..store import Store
from ..tools.registry import Tool, obj

EventFn = Callable[[str, dict], None]
AskFn = Callable[[str, list[str], "str | None"], str]  # (question, options, ask_who) -> answer


class Stop(Exception):
    """The task must stop (quota gone, LLM failure). Message is shown to the user."""


def inline_refs(schema: dict) -> dict:
    """Gemini's schema support is safest without $ref/$defs, so inline them."""
    defs = schema.get("$defs", {})

    def walk(node):
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(defs[node["$ref"].split("/")[-1]])
            return {k: walk(v) for k, v in node.items() if k not in ("$defs", "title")}
        if isinstance(node, list):
            return [walk(x) for x in node]
        return node

    return walk(schema)


def soul() -> str:
    return SETTINGS.soul_path.read_text(encoding="utf-8") if SETTINGS.soul_path.exists() else ""


def now_text() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d（%a）%H:%M")


class Ctx:
    """Per-task context shared by the agents of one task."""

    def __init__(self, task_id: int, llm: LLM, store: Store, skills: Skills, on_event: EventFn, ask: AskFn,
                 goal: str, speaker: str):
        self.task_id, self.llm, self.store, self.skills = task_id, llm, store, skills
        self.on_event, self.ask_fn, self.goal = on_event, ask, goal
        self.speaker = speaker              # roommate name, or "系統" for scheduled runs
        self.user_texts: list[str] = [goal]  # everything people said in this task (Policy checks numbers against it)
        self.state: dict[str, Any] = {"refused": []}

    def ask(self, question: str, options: list[str], who: str | None = None) -> str:
        answer = self.ask_fn(question, options, who)
        self.user_texts.append(answer)
        return answer


def common_tools(ctx: Ctx, agent: str, skill_names: list[str] | None = None, can_ask: bool = True) -> list[Tool]:
    S = {"type": "string"}
    out = []
    if skill_names:
        def load(name: str) -> dict:
            if name not in skill_names:
                return {"ok": False, "error": "skill_not_for_you", "detail": f"你可以用的 Skill：{', '.join(skill_names)}"}
            ctx.on_event("skill", {"agent": agent, "name": name})
            return ctx.skills.load(name)
        out.append(Tool("load_skill", "載入一份 Skill（判斷標準與換算表）。", obj({"name": S}, ["name"]), "meta", load))
    if can_ask:
        out.append(Tool("ask_user", "在 Discord 問人並等待回答。資料不清楚、數字對不上、需要人決定時用。一次只問一件事。"
                        "預設問這次說話的人；要問另一位室友就填 who（例：餘額變多，問另一位是不是儲值過）。"
                        "options 是讓對方直接點的簡短答案（例：「有，儲了 400」「沒有」），對方也可以自己打字。",
                        obj({"question": S, "who": {"type": "string", "description": "要問的室友名稱；不填＝說話的人"},
                             "options": {"type": "array", "items": S,
                                         "description": "2–4 個簡短答案，每個 15 字內"}}, ["question"]), "meta",
                        lambda question, options=None, who=None: {"ok": True, "data": {
                            "answer": ctx.ask(question, options or [], who or None)}}))
    return out


PARALLEL_HINT = ("\n\n## 省呼叫次數\n"
                 "需要好幾個工具時（例如 load_skill 和查資料），在同一回合一起呼叫，不要一個一個來。")


def run_loop(ctx: Ctx, agent: str, system: str, user_msg: str, tools: list[Tool],
             final: dict[str, Callable[[dict], tuple[bool, Any]]], max_steps: int) -> Any:
    """Run one agent until a final tool accepts. final[name](args) -> (accepted, value_or_feedback).

    If a final tool rejects (accepted=False), the feedback is returned to the agent so it can fix it.
    Plain-text replies count as the agent's answer: returned as {"text": ...}.
    """
    by_name = {t.name: t for t in tools}
    system = system + PARALLEL_HINT
    contents = [types.Content(role="user", parts=[types.Part(text=user_msg)])]
    for _ in range(max_steps):
        try:
            resp = ctx.llm.generate(system, contents, tools)
        except AllModelsExhausted:
            raise Stop("今天的 Gemini 免費額度全部用完了，請明天（台灣時間下午 4 點後）再試。")
        except BudgetExceeded:
            raise Stop("這個任務已達 LLM 呼叫上限，先停止。")
        except Exception as e:  # noqa: BLE001
            code = getattr(e, "code", "")
            ctx.store.log_step(ctx.task_id, agent, "error", "llm", {}, str(e)[:1500], False, 0)
            raise Stop(f"LLM 呼叫失敗：{type(e).__name__} {code}".strip())
        cand = resp.candidates[0].content if resp.candidates else None
        if cand is None:
            raise Stop("LLM 沒有回應內容")
        contents.append(cand)
        calls = resp.function_calls or []
        if not calls:
            text = (resp.text or "").strip()
            ctx.store.log_step(ctx.task_id, agent, "answer", "text", {}, text, True, 0)
            return {"text": text or "（沒有回應）"}
        parts = []
        for fc in calls:
            name, args = fc.name, dict(fc.args or {})
            ctx.on_event("tool_call", {"agent": agent, "name": name, "args": args})
            t0 = time.time()
            if name in final:
                accepted, value = final[name](args)
                ms = int((time.time() - t0) * 1000)
                ctx.store.log_step(ctx.task_id, agent, "final", name, args,
                                   value if not accepted else "accepted", accepted, ms)
                if accepted:
                    return value
                parts.append(types.Part.from_function_response(name=name, response=value))
                continue
            tool = by_name.get(name)
            if tool is None:
                out = {"ok": False, "error": "unknown_tool", "detail": name}
            else:
                try:
                    out = tool.func(**args)
                except Stop:
                    raise
                except TypeError as e:
                    out = {"ok": False, "error": "bad_args", "detail": str(e)[:200]}
                except Exception as e:  # noqa: BLE001
                    out = {"ok": False, "error": "tool_exception", "detail": f"{type(e).__name__}: {str(e)[:200]}"}
            ms = int((time.time() - t0) * 1000)
            ctx.store.log_step(ctx.task_id, agent, tool.kind if tool else "?", name, args, out, bool(out.get("ok")), ms)
            ctx.on_event("tool_result", {"agent": agent, "name": name, "ok": out.get("ok"), "result": out, "ms": ms})
            parts.append(types.Part.from_function_response(name=name, response=out))
        contents.append(types.Content(role="user", parts=parts))
    raise Stop(f"{agent} 已達最大步數 {max_steps}，停止。")
