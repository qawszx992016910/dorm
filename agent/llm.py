"""Gemini wrapper: function-calling only, call counting, retries, and a model fallback chain.

Free tier = about 20 requests per day PER MODEL. When one model's daily quota is used up we
switch to the next model in GEMINI_MODELS and remember that for the rest of the day
(data/quota.json), so later tasks do not waste a call on an exhausted model.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
import time
from pathlib import Path

from google import genai
from google.genai import errors, types

from .tools.registry import Tool


class BudgetExceeded(Exception):
    pass


class AllModelsExhausted(Exception):
    pass


# models that answered 503 / timed out are skipped for a while (shared by all tasks in this process)
_COOLDOWN: dict[str, float] = {}
OVERLOAD_COOLDOWN = 600       # seconds
RATE_LIMIT_WAIT_MAX = 30      # per-minute limit: wait at most this long, then retry the same model


class LLM:
    def __init__(self, api_key: str, models: list[str], max_calls: int, quota_file: Path):
        self.client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=40_000))
        self.on_note = None  # optional callback: short progress notes (model busy -> switched)
        self.models = list(models)
        self.max_calls = max_calls
        self.calls = 0
        self.quota_file = quota_file
        self.used_models: list[str] = []  # for the log / report

    # ── daily-exhausted bookkeeping ──
    def _exhausted(self) -> set[str]:
        try:
            data = json.loads(self.quota_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return set()
        return set(data.get(dt.date.today().isoformat(), []))

    def _mark_exhausted(self, model: str) -> None:
        today = dt.date.today().isoformat()
        ex = self._exhausted() | {model}
        self.quota_file.parent.mkdir(parents=True, exist_ok=True)
        self.quota_file.write_text(json.dumps({today: sorted(ex)}), encoding="utf-8")

    def current_model(self) -> str:
        ex = self._exhausted()
        for m in self.models:
            if m not in ex:
                return m
        raise AllModelsExhausted("all Gemini models used up today's free quota: " + ", ".join(self.models))

    @staticmethod
    def declarations(tools: list[Tool]) -> list[types.Tool]:
        return [types.Tool(function_declarations=[
            types.FunctionDeclaration(name=t.name, description=t.description, parameters_json_schema=t.parameters)
            for t in tools
        ])]

    def _log(self, model: str, t0: float, outcome: str) -> None:
        print(f"[llm] {model} {time.time() - t0:.1f}s {outcome}", file=sys.stderr, flush=True)

    def generate(self, system: str, contents: list[types.Content], tools: list[Tool]) -> types.GenerateContentResponse:
        """One model call. A busy / slow model is skipped right away (no long sleeps): the next model in
        the list is tried; only when every model was busy do we wait a few seconds and go round once more."""
        config = types.GenerateContentConfig(
            system_instruction=system,
            tools=self.declarations(tools) if tools else None,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            temperature=0.2,
        )
        busy: set[str] = set()
        waited = False
        rate_waits = 0
        while True:
            if self.calls >= self.max_calls:
                raise BudgetExceeded(f"LLM call budget ({self.max_calls}) used up")
            ex = self._exhausted()
            usable = [m for m in self.models if m not in ex]
            if not usable:
                raise AllModelsExhausted("all Gemini models used up today's free quota: " + ", ".join(self.models))
            cool = [m for m in usable if _COOLDOWN.get(m, 0) > time.time()]
            fresh = [m for m in usable if m not in busy and m not in cool] or [m for m in usable if m not in busy]
            if not fresh:
                if waited:
                    raise RuntimeError("Gemini 全部模型都忙碌或逾時，請稍後再試")
                waited, busy = True, set()
                time.sleep(5)
                fresh = usable
            model = fresh[0]
            self.calls += 1
            t0 = time.time()
            try:
                resp = self.client.models.generate_content(model=model, contents=contents, config=config)
                self._log(model, t0, "ok")
                if not self.used_models or self.used_models[-1] != model:
                    self.used_models.append(model)
                if self.models[0] != model:      # keep using the model that answered for the rest of the task
                    self.models.remove(model)
                    self.models.insert(0, model)
                return resp
            except errors.APIError as e:
                self._log(model, t0, f"APIError {e.code}")
                if e.code == 429 and "PerDay" in str(e):
                    self._mark_exhausted(model)
                    self._note(f"{model} 今天的免費額度用完，改用下一個模型")
                    continue
                if e.code == 429 and rate_waits < 2:          # per-minute limit: short wait, same model
                    m = re.search(r"retry in ([\d.]+)s", str(e)) or re.search(r"retryDelay['\"]?:\s*['\"]?(\d+)", str(e))
                    wait = min(float(m.group(1)) if m else 12.0, RATE_LIMIT_WAIT_MAX)
                    rate_waits += 1
                    self._note(f"{model} 達到每分鐘次數上限，等 {wait:.0f} 秒再試")
                    time.sleep(wait)
                    continue
                if e.code in (429, 500, 503, 504):
                    busy.add(model)
                    if e.code != 429:
                        _COOLDOWN[model] = time.time() + OVERLOAD_COOLDOWN
                    self._note(f"{model} 忙碌（{e.code}），改用下一個模型")
                    continue
                raise
            except Exception as e:  # noqa: BLE001  (timeouts / network errors)
                self._log(model, t0, type(e).__name__)
                if "timeout" in type(e).__name__.lower() or "timeout" in str(e).lower() or isinstance(e, OSError):
                    busy.add(model)
                    _COOLDOWN[model] = time.time() + OVERLOAD_COOLDOWN
                    self._note(f"{model} 回應逾時，改用下一個模型")
                    continue
                raise

    def _note(self, text: str) -> None:
        if self.on_note:
            self.on_note(text)
