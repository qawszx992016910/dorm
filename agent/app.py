"""Wiring: Sheets, tools, the four agents, and one entry point used by both the CLI and Discord."""
from __future__ import annotations

from dataclasses import dataclass

from .agents.accounts import AccountsAgent
from .agents.base import AskFn, Ctx, EventFn
from .agents.checker import FairnessChecker
from .agents.manager import Manager
from .agents.supplies import SuppliesAgent
from .config import SETTINGS
from .llm import LLM
from .models import TaskResult
from .sheets import SheetsDB
from .skills import Skills
from .store import Store
from .tools.dorm_tools import DormTools, Writer
from .tools.registry import Registry


@dataclass
class App:
    db: object
    store: Store
    skills: Skills
    registry: Registry
    writer: Writer
    manager: Manager

    def new_llm(self) -> LLM:
        return LLM(SETTINGS.gemini_api_key, list(SETTINGS.gemini_models), SETTINGS.max_llm_calls_per_task,
                   SETTINGS.quota_path)

    def run_task(self, goal: str, speaker: str, on_event: EventFn, ask: AskFn,
                 refused: list[str] | None = None) -> tuple[int, TaskResult]:
        task_id = self.store.new_task(f"[{speaker}] {goal}")
        llm = self.new_llm()
        llm.on_note = lambda text: on_event("llm_note", {"text": text})
        ctx = Ctx(task_id, llm, self.store, self.skills, on_event, ask, goal, speaker)
        ctx.state["refused"] = list(refused or [])
        on_event("task_start", {"task_id": task_id, "goal": goal, "speaker": speaker})
        result = self.manager.run(ctx)
        result.llm_calls = llm.calls
        result.steps = len(self.store.steps(task_id))
        self.store.finish_task(task_id, result.status, result.model_dump())
        on_event("task_end", {"task_id": task_id, "status": result.status, "llm_calls": llm.calls,
                              "models": llm.used_models})
        return task_id, result


def build_app(db=None) -> App:
    db = db or SheetsDB(str(SETTINGS.service_account_file), SETTINGS.sheet_id)
    reg = Registry()
    DormTools(db).register(reg)
    store = Store(SETTINGS.db_path)
    skills = Skills(SETTINGS.skills_dir)
    manager = Manager(db, SuppliesAgent(reg), AccountsAgent(reg, db), FairnessChecker(db))
    return App(db, store, skills, reg, Writer(db), manager)
