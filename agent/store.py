"""SQLite execution log: tasks and every step (which agent, which tool, input, output, time)."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.lock = threading.RLock()
        with self.lock:
            self.db.executescript("""
            CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY, goal TEXT, status TEXT,
                result TEXT, created REAL, finished REAL);
            CREATE TABLE IF NOT EXISTS steps(id INTEGER PRIMARY KEY, task_id INTEGER, agent TEXT, kind TEXT,
                tool TEXT, args TEXT, result TEXT, ok INTEGER, ms INTEGER, ts REAL);
            """)
            self.db.commit()

    def new_task(self, goal: str) -> int:
        with self.lock:
            cur = self.db.execute("INSERT INTO tasks(goal,status,created) VALUES(?,?,?)", (goal, "running", time.time()))
            self.db.commit()
            return int(cur.lastrowid)

    def finish_task(self, task_id: int, status: str, result: dict[str, Any]) -> None:
        with self.lock:
            self.db.execute("UPDATE tasks SET status=?, result=?, finished=? WHERE id=?",
                            (status, json.dumps(result, ensure_ascii=False, default=str), time.time(), task_id))
            self.db.commit()

    def log_step(self, task_id: int, agent: str, kind: str, tool: str, args: Any, result: Any, ok: bool, ms: int) -> None:
        with self.lock:
            self.db.execute("INSERT INTO steps(task_id,agent,kind,tool,args,result,ok,ms,ts) VALUES(?,?,?,?,?,?,?,?,?)",
                            (task_id, agent, kind, tool, json.dumps(args, ensure_ascii=False, default=str)[:4000],
                             json.dumps(result, ensure_ascii=False, default=str)[:8000], int(ok), ms, time.time()))
            self.db.commit()

    def steps(self, task_id: int) -> list[dict[str, Any]]:
        with self.lock:
            cur = self.db.execute("SELECT agent,kind,tool,ok,ms FROM steps WHERE task_id=? ORDER BY id", (task_id,))
            return [dict(zip(("agent", "kind", "tool", "ok", "ms"), r)) for r in cur.fetchall()]
