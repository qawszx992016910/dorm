"""Terminal entry for testing without Discord.

    python -m agent.cli --as 小明 "冷氣卡剩 180"
    python -m agent.cli --as 系統 "（排程）每週檢查"

Questions are answered by typing; writes and assignments are only applied after typing y.
"""
from __future__ import annotations

import argparse
import json
import sys

from .app import build_app


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--as", dest="speaker", required=True, help="室友名稱，或「系統」")
    ap.add_argument("text")
    args = ap.parse_args()
    app = build_app()

    def on_event(kind: str, p: dict) -> None:
        if kind == "delegate":
            print(f"➜ {p['to']}：{p['request'][:80]}")
        elif kind == "skill":
            print(f"  📘 {p['name']}")
        elif kind == "tool_call" and p["name"] not in ("finish", "answer", "report"):
            print(f"  🔧 {p['name']} {json.dumps(p['args'], ensure_ascii=False)[:100]}")
        elif kind == "policy_reject":
            for v in p["violations"]:
                print(f"  🛡 Policy 退回：{v}")
        elif kind == "check_result":
            print(f"  🔍 檢查：{'通過' if p['passed'] else '不通過'} {p['violations']}")
        elif kind == "task_end":
            print(f"-- LLM {p['llm_calls']} 次 {p['models']}")

    def ask(q: str, options: list[str], who: str | None) -> str:
        return input(f"❓ {('@' + who + ' ') if who else ''}{q} {options} > ").strip()

    task_id, res = app.run_task(args.text, args.speaker, on_event, ask)
    print(f"\n[{res.status}] {res.message}")
    if res.status == "write_ready" and res.draft:
        print(json.dumps(res.draft.model_dump(), ensure_ascii=False, indent=1))
        if input("寫入？(y/n) ").strip().lower() == "y":
            print(app.writer.execute(res.draft, args.speaker))
    elif res.status == "assign_ready" and res.assignment:
        print(json.dumps(res.assignment.model_dump(), ensure_ascii=False, indent=1))
        if input("存成指派（待回覆）？(y/n) ").strip().lower() == "y":
            print(app.writer.save_assignment(res.assignment))


if __name__ == "__main__":
    main()
