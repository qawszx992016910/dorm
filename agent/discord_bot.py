"""Discord entry (one dorm channel, several roommates).

/join [名稱]  - register yourself as a roommate (needed before using /ask)
/ask <一句話> - the Manager agent decides the path; each task gets its own thread showing which agent is
                working, which Skill was loaded, Policy rejections and the fairness check.
/status      - AC card forecast, supplies, open assignments, who paid what (no LLM)
/weekly      - run the weekly check now (it also runs by itself every Sunday 20:00)

Only the person concerned can press the buttons: a write draft is confirmed by the roommate it is about;
an assignment is accepted or refused by the assignee. A refusal triggers a re-assignment (at most 2 rounds).
Every day at 22:00 the program checks the AC card; only if it may run out within a day does an agent run.

    python -m agent.discord_bot
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import sys
from typing import Any, Awaitable, Callable

import discord
from discord import app_commands
from discord.ext import tasks

from . import dorm
from .app import build_app
from .config import SETTINGS

ASK_TIMEOUT = 600
STOP_TEXT = "（沒有人回答）"
MAX_REASSIGN = 2
GREEN, BLUE, RED, GOLD, ORANGE = 0x57F287, 0x5865F2, 0xED4245, 0xFEE75C, 0xE67E22


def short(text: str, n: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def mention(name: str) -> str:
    i = dorm.id_of(bot.app.db, name)
    return f"<@{i}>" if i else name


# ── progress message ──
class Progress:
    """One message per task that is edited as the agents work (avoids flooding the thread)."""

    def __init__(self, thread: discord.Thread):
        self.thread, self.lines, self.msg, self.dirty = thread, [], None, False
        self.lock = asyncio.Lock()

    def add(self, line: str) -> None:
        self.lines.append(line)
        self.dirty = True

    async def flush(self, force: bool = False) -> None:
        async with self.lock:
            if (not self.dirty and not force) or not self.lines:
                return
            self.dirty = False
            text = "\n".join(self.lines)
            if self.msg is None or len(text) > 1900:
                if self.msg is not None:
                    self.lines = self.lines[-1:]
                    text = self.lines[0]
                self.msg = await self.thread.send(text[:1990], allowed_mentions=discord.AllowedMentions.none())
            else:
                await self.msg.edit(content=text[:1990], allowed_mentions=discord.AllowedMentions.none())


_HIDDEN = {"finish", "answer", "report", "load_skill", "ask_user", "ask_supplies_agent", "ask_accounts_agent",
           "propose_assignment", "record_change", "submit_draft", "cannot_do"}


def fmt_event(kind: str, p: dict) -> str | None:
    if kind == "delegate":
        return f"**➜ {p['to']} Agent**　{short(p['request'], 60)}"
    if kind == "skill":
        return f"- 📘 載入 Skill `{p['name']}`"
    if kind == "tool_call" and p["name"] in ("submit_draft", "propose_assignment"):
        return "- 📝 提出草稿" if p["name"] == "submit_draft" else "- 📝 提出指派"
    if kind == "tool_call" and p["name"] not in _HIDDEN:
        args = "、".join(f"{v}" for v in p["args"].values() if v not in ("", None, 0, False))
        return f"- 🔧 `{p['name']}`" + (f"　{short(args, 40)}" if args else "")
    if kind == "policy_reject":
        return "\n".join(f"- 🛡 Policy 退回：{short(v, 90)}" for v in p["violations"])
    if kind == "check_result":
        mark = "✅ 通過" if p["passed"] else "❌ 不通過"
        lines = [f"**🔍 公平檢查　{mark}**"]
        for x in p["fairness"]["people"]:
            flag = "" if x["available"] else "（不能指派）"
            lines.append(f"- {x['name']}：{p['fairness']['window_days']} 天內出 {x['paid']} 元、跑 {x['trips']} 趟{flag}")
        lines += [f"- ❌ {short(v, 90)}" for v in p["violations"]]
        return "\n".join(lines)
    if kind == "llm_note":
        return f"- ⏳ {p['text']}"
    if kind == "task_end":
        return f"-# 結束・LLM 呼叫 {p['llm_calls']} 次"
    return None


# ── buttons ──
def _deny(inter: discord.Interaction, allowed: set[str]) -> bool:
    """Fail closed: nobody may press when the allowed set is empty."""
    return not allowed or str(inter.user.id) not in allowed


class AnswerModal(discord.ui.Modal, title="回答"):
    answer = discord.ui.TextInput(label="你的回答", style=discord.TextStyle.paragraph, max_length=500)

    def __init__(self, on_text: Callable[[discord.Interaction, str], Awaitable[None]], title: str = "回答"):
        super().__init__(timeout=ASK_TIMEOUT, title=title)
        self.on_text = on_text

    async def on_submit(self, inter: discord.Interaction):
        await self.on_text(inter, str(self.answer.value).strip())


class ChoiceView(discord.ui.View):
    """Option buttons + 「打字回答」. Only `allowed` Discord IDs may answer."""

    def __init__(self, fut: asyncio.Future, options: list[str], allowed: set[str]):
        super().__init__(timeout=ASK_TIMEOUT)
        self.fut, self.allowed = fut, allowed
        for opt in options[:4]:
            b = discord.ui.Button(label=opt[:80], style=discord.ButtonStyle.primary)
            b.callback = self._make(opt)
            self.add_item(b)
        t = discord.ui.Button(label="✍️ 打字回答", style=discord.ButtonStyle.secondary)
        t.callback = self._typing
        self.add_item(t)

    async def _set(self, inter: discord.Interaction, text: str):
        if not self.fut.done():
            self.fut.set_result(text)
        self.stop()
        await inter.response.edit_message(content=f"{inter.message.content}\n➡️ **{text[:200]}**", view=None)

    async def _typing(self, inter: discord.Interaction):
        if _deny(inter, self.allowed):
            return await inter.response.send_message("這題不是問你的喔。", ephemeral=True)
        await inter.response.send_modal(AnswerModal(self._set))

    def _make(self, opt: str):
        async def cb(inter: discord.Interaction):
            if _deny(inter, self.allowed):
                return await inter.response.send_message("這題不是問你的喔。", ephemeral=True)
            await self._set(inter, opt)
        return cb


class ConfirmView(discord.ui.View):
    """確認 / 取消 for a write draft; only the roommate the draft is about can press."""

    def __init__(self, allowed: set[str], on_yes: Callable[[], Awaitable[None]], who: str):
        super().__init__(timeout=6 * 3600)
        self.allowed, self.on_yes, self.who = allowed, on_yes, who

    async def _check(self, inter: discord.Interaction) -> bool:
        if _deny(inter, self.allowed):
            await inter.response.send_message(f"只有 {self.who} 本人能確認。", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="確認", style=discord.ButtonStyle.success)
    async def yes(self, inter: discord.Interaction, _):
        if not await self._check(inter):
            return
        self.stop()
        await inter.response.edit_message(view=None)
        await inter.followup.send(f"➡️ {self.who} 已確認，寫入中…")
        await self.on_yes()

    @discord.ui.button(label="取消", style=discord.ButtonStyle.secondary)
    async def no(self, inter: discord.Interaction, _):
        if not await self._check(inter):
            return
        self.stop()
        await inter.response.edit_message(view=None)
        await inter.followup.send(f"➡️ {self.who} 取消了，沒有寫入任何資料。")


class AssignView(discord.ui.View):
    """接受 / 不方便 for an assignment; only the assignee can press."""

    def __init__(self, chain: dict, aid: str, assignee: str, allowed: set[str], thread: discord.Thread):
        super().__init__(timeout=24 * 3600)
        self.chain, self.aid, self.assignee, self.allowed, self.thread = chain, aid, assignee, allowed, thread

    async def _check(self, inter: discord.Interaction) -> bool:
        if _deny(inter, self.allowed):
            await inter.response.send_message(f"只有 {self.assignee} 本人能回覆這個指派。", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="接受", style=discord.ButtonStyle.success)
    async def accept(self, inter: discord.Interaction, _):
        if not await self._check(inter):
            return
        self.stop()
        await inter.response.edit_message(view=None)
        out = await asyncio.to_thread(bot.app.writer.set_assignment_status, self.aid, "接受", "")
        await self.thread.send(embed=write_result(out, [f"{self.assignee} 接受了指派 {self.aid}，做完後跟我說一聲（例：/ask 儲好了，現在 520）"]))

    @discord.ui.button(label="不方便", style=discord.ButtonStyle.danger)
    async def refuse(self, inter: discord.Interaction, _):
        if not await self._check(inter):
            return

        async def on_reason(minter: discord.Interaction, reason: str):
            self.stop()
            await minter.response.edit_message(view=None)
            await self.thread.send(f"➡️ {self.assignee} 不方便：{reason}")
            await asyncio.to_thread(bot.app.writer.set_assignment_status, self.aid, "不方便", reason)
            await bot.reassign(self.thread, self.chain, self.assignee, reason)

        await inter.response.send_modal(AnswerModal(on_reason, title="為什麼不方便？（會用來重新安排）"))


# ── embeds ──
_OP_GROUP = {"add_expense": "💰 記帳", "add_supply": "📦 物資增加", "set_supply": "📦 物資數量",
             "ac_report": "❄️ 冷氣卡餘額", "ac_topup": "❄️ 冷氣卡儲值", "add_unavailable": "🙅 不方便期間",
             "complete_assignment": "✅ 完成指派"}


def draft_embed(res, who: str) -> discord.Embed:
    e = discord.Embed(title=f"📝 {who} 的紀錄預覽", description=short(res.message, 300), color=GOLD)
    groups: dict[str, list[str]] = {}
    for op in res.draft.ops:
        u = op.unit or ""
        row = {
            "add_expense": lambda: f"- {op.item}" + (f" {op.qty:g}{u}" if op.qty else "") + f"　{op.amount:g} 元",
            "add_supply": lambda: f"- {op.item} +{op.qty:g}{u}",
            "set_supply": lambda: f"- {op.item} → 剩 {op.qty:g}{u}",
            "ac_report": lambda: f"- 讀卡機餘額 {op.balance:g} 元",
            "ac_topup": lambda: f"- 儲值 {op.amount:g} 元，儲完餘額 {op.balance:g} 元（會記進帳本）",
            "add_unavailable": lambda: f"- {op.start}～{op.end}　{op.reason or ''}",
            "complete_assignment": lambda: f"- 指派 {op.assignment_id}",
        }[op.op]()
        groups.setdefault(_OP_GROUP[op.op], []).append(row)
    for name, rows in groups.items():
        e.add_field(name=name, value="\n".join(rows)[:1024], inline=False)
    if res.draft.private_excluded:
        e.add_field(name="🙈 私用、不記帳", value="、".join(res.draft.private_excluded)[:1024], inline=False)
    e.set_footer(text=f"只有 {who} 本人能按確認。確認後寫入 Google Sheets 並讀回核對。")
    return e


def assign_embed(res, aid: str) -> discord.Embed:
    a, ck = res.assignment, res.check
    e = discord.Embed(title=f"🙋 指派：{a.task}", color=ORANGE,
                      description=f"**{a.assignee}**，期限 **{a.deadline}**\n{short(a.reason, 400)}")
    if ck.get("ac"):
        ac = ck["ac"]
        e.add_field(name="❄️ 冷氣卡（預估）",
                    value=f"- 現在約 {ac['estimated_balance_now']} 元\n- 預估 {ac['zero_time_estimate']} 歸零\n"
                          f"- 依據：{ac['weather']['source']}；{ac['calibration']['note']}", inline=False)
    fair = ck["fairness"]
    rows = [f"- {p['name']}：出 {p['paid']} 元、跑 {p['trips']} 趟" + ("（不能指派）" if not p["available"] else "")
            for p in fair["people"]]
    e.add_field(name=f"⚖️ 最近 {fair['window_days']} 天（程式計算）", value="\n".join(rows)[:1024], inline=False)
    if a.exception_reason:
        e.add_field(name="為什麼不是程式建議的人", value=short(a.exception_reason, 300), inline=False)
    if ck.get("summary"):
        e.add_field(name="🔍 公平檢查", value=short(ck["summary"], 300), inline=False)
    e.set_footer(text=f"指派 {aid}・只有 {a.assignee} 本人能按「接受」或「不方便」。")
    return e


def answer_embed(res) -> discord.Embed:
    if res.status == "blocked":
        return discord.Embed(title="⚠️ 先停下來", description=res.message[:4000], color=RED)
    return discord.Embed(description=(res.message or "（沒有回覆）")[:4000], color=BLUE)


def write_result(out: dict, done: list[str] | None = None) -> discord.Embed:
    if out.get("verified"):
        return discord.Embed(title="✅ 已寫入並讀回確認", color=GREEN,
                             description="\n".join(f"- {d}" for d in (done or out.get("done", [])))[:4000])
    return discord.Embed(title="⚠️ 寫入後讀回不一致，請到試算表確認", color=RED,
                         description="\n".join(f"- {p}" for p in out.get("problems", []))[:4000])


# ── bot ──
class Bot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self)
        self.app = build_app()
        self.busy = asyncio.Lock()

    async def setup_hook(self) -> None:
        ch = await self.fetch_channel(int(SETTINGS.discord_channel_id))
        guild = discord.Object(id=ch.guild.id)
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)
        self.scheduler.start()

    async def on_ready(self) -> None:
        print(f"logged in as {self.user}; channel {SETTINGS.discord_channel_id}", flush=True)

    # ── running a task ──
    async def run_task(self, thread: discord.Thread, goal: str, speaker: str, chain: dict | None = None) -> None:
        """Run one agent task in a worker thread and post the result. Caller holds self.busy."""
        loop = asyncio.get_running_loop()
        prog = Progress(thread)
        db = self.app.db
        chain = chain or {"goal": goal, "speaker": speaker, "refused": [], "round": 0}

        def on_event(kind: str, p: dict) -> None:
            line = fmt_event(kind, p)
            if line:
                prog.add(line)
                asyncio.run_coroutine_threadsafe(prog.flush(), loop)

        def ask(question: str, options: list[str], who: str | None) -> str:
            target = who if who in dorm.names(db) else (speaker if speaker in dorm.names(db) else None)
            allowed = {dorm.id_of(db, target)} if target else {m["id"] for m in dorm.roommates(db)}

            async def _ask() -> str:
                await prog.flush(force=True)
                fut = loop.create_future()
                head = mention(target) + " " if target else ""
                await thread.send(f"❓ {head}**{question}**", view=ChoiceView(fut, options, allowed))
                try:
                    return await asyncio.wait_for(fut, ASK_TIMEOUT)
                except asyncio.TimeoutError:
                    return STOP_TEXT
            answer = asyncio.run_coroutine_threadsafe(_ask(), loop).result()
            prog.add(f"- 💬 {target or '回答'}：{short(answer, 80)}")
            return answer

        _, res = await asyncio.to_thread(self.app.run_task, goal, speaker, on_event, ask, chain["refused"])
        await prog.flush(force=True)

        if res.status == "write_ready" and res.draft:
            who = res.draft.ops[0].who
            wid = dorm.id_of(db, who)
            if not wid or any(op.who != who for op in res.draft.ops):
                await thread.send(embed=discord.Embed(title="⚠️ 無法確認", color=RED,
                                                      description="這份紀錄的當事人不是已登記的室友（或涉及多人），沒有寫入。"))
                return

            async def on_yes() -> None:
                out = await asyncio.to_thread(self.app.writer.execute, res.draft, who)
                await thread.send(embed=write_result(out))

            await thread.send(content=f"{mention(who)} 請確認", embed=draft_embed(res, who),
                              view=ConfirmView({wid}, on_yes, who))
        elif res.status == "assign_ready" and res.assignment:
            a = res.assignment
            aid_ = dorm.id_of(db, a.assignee)
            if not aid_:
                await thread.send(embed=discord.Embed(title="⚠️ 無法指派", color=RED,
                                                      description=f"「{a.assignee}」不是已登記的室友。"))
                return
            saved = await asyncio.to_thread(self.app.writer.save_assignment, a)
            if not saved["verified"]:
                await thread.send(embed=write_result(saved))
                return
            await thread.send(content=f"{mention(a.assignee)} 這次拜託你", embed=assign_embed(res, saved["id"]),
                              view=AssignView(chain, saved["id"], a.assignee, {aid_}, thread))
        else:
            await thread.send(embed=answer_embed(res))

    async def reassign(self, thread: discord.Thread, chain: dict, who: str, reason: str) -> None:
        chain["refused"].append(who)
        chain["round"] += 1
        if chain["round"] > MAX_REASSIGN:
            await thread.send(embed=discord.Embed(
                title="⚠️ 已改派 2 次仍沒有人能去", color=RED,
                description="不再自動改派。請兩位直接討論，或用 /ask 補充誰什麼時候方便。"))
            return
        goal = (f"（系統）{who} 對指派按了「不方便」，原因：{reason}。這是第 {chain['round']} 次改派"
                f"（最多 {MAX_REASSIGN} 次）。請重新決定。原本的要求：{chain['goal']}")
        async with self.busy:
            await self.run_task(thread, goal, chain["speaker"], chain)

    async def start_in_channel(self, title: str, goal: str, speaker: str) -> None:
        """Scheduled runs: post a message in the channel, open a thread, run the task."""
        ch = self.get_channel(int(SETTINGS.discord_channel_id)) or await self.fetch_channel(int(SETTINGS.discord_channel_id))
        msg = await ch.send(title)
        thread = await msg.create_thread(name=title[:90], auto_archive_duration=1440)
        async with self.busy:
            await self.run_task(thread, goal, speaker)

    # ── schedules ──
    def _sched_state(self) -> dict:
        try:
            return json.loads(SETTINGS.schedule_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def _sched_mark(self, key: str, value: str) -> None:
        s = self._sched_state()
        s[key] = value
        SETTINGS.schedule_path.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS.schedule_path.write_text(json.dumps(s), encoding="utf-8")

    @tasks.loop(minutes=1)
    async def scheduler(self) -> None:
        t = dt.datetime.now()
        day = t.date().isoformat()
        state = self._sched_state()
        try:
            if t.weekday() == SETTINGS.weekly_weekday and t.hour == SETTINGS.weekly_hour and state.get("weekly") != day:
                self._sched_mark("weekly", day)
                await self.start_in_channel("📅 每週檢查（自動）", WEEKLY_GOAL, "系統")
            if t.hour == SETTINGS.daily_ac_hour and state.get("daily_ac") != day:
                self._sched_mark("daily_ac", day)
                ac = await asyncio.to_thread(dorm.ac_status, self.app.db)
                open_ac = [a for a in dorm.assignments(self.app.db, True) if a["kind"] == "冷氣卡儲值"]
                if ac.get("known") and ac["urgency"] == "urgent" and not open_ac:
                    await self.start_in_channel("🚨 冷氣卡快用完了（自動檢查）", AC_URGENT_GOAL, "系統")
        except Exception as e:  # noqa: BLE001
            print("scheduler error:", repr(e), file=sys.stderr, flush=True)

    @scheduler.before_loop
    async def _wait_ready(self) -> None:
        await self.wait_until_ready()


WEEKLY_GOAL = "（排程）每週檢查：看冷氣卡、這週天氣、哪些物資快用完、有沒有未完成的指派，照 weekly-report 決定要不要指派，並簡短提醒大家。"
AC_URGENT_GOAL = "（排程）程式檢查發現冷氣卡預估 1 天內會歸零，而且還沒有人被指派去儲值。請決定誰去儲值。"

bot = Bot()


def in_channel(inter: discord.Interaction) -> bool:
    return str(inter.channel_id) == str(SETTINGS.discord_channel_id)


@bot.tree.command(name="join", description="登記成這間寢室的室友（第一次使用前要做）")
@app_commands.describe(name="大家怎麼叫你（不填就用你的顯示名稱）")
async def join_cmd(inter: discord.Interaction, name: str | None = None):
    if not in_channel(inter):
        return await inter.response.send_message("請在寢室頻道使用。", ephemeral=True)
    name = (name or inter.user.display_name).strip()[:20]
    await inter.response.defer()
    out = await asyncio.to_thread(bot.app.writer.join, str(inter.user.id), name)
    if not out["ok"]:
        return await inter.followup.send(f"⚠️ {out.get('error', '登記失敗，請稍後再試')}")
    mates = "、".join(dorm.names(bot.app.db))
    await inter.followup.send(f"✅ {'已更新' if out.get('updated') else '已登記'}：**{name}**（讀回確認）。目前室友：{mates}")


@bot.tree.command(name="ask", description="跟寢室管家說一句話：回報、記帳、問冷氣卡、誰去買…")
@app_commands.describe(text="例：冷氣卡剩 180／我買了衛生紙一串 129／這週誰去儲值？／我 12/22 到 12/26 期末考")
async def ask_cmd(inter: discord.Interaction, text: str):
    if not in_channel(inter):
        return await inter.response.send_message("請在寢室頻道使用。", ephemeral=True)
    speaker = dorm.name_of(bot.app.db, str(inter.user.id))
    if not speaker:
        return await inter.response.send_message("請先用 /join 登記成室友。", ephemeral=True)
    if bot.busy.locked():
        return await inter.response.send_message("上一個任務還在進行，請稍候。", ephemeral=True)
    async with bot.busy:
        try:
            await inter.response.send_message(f"🏠 **{speaker}**：{text}")
            msg = await inter.original_response()
            thread = await msg.create_thread(name=f"{speaker}：{text}"[:90], auto_archive_duration=1440)
            await bot.run_task(thread, text, speaker)
        except Exception as e:  # noqa: BLE001
            print("task error:", repr(e), file=sys.stderr, flush=True)
            try:
                await inter.followup.send(f"⚠️ 發生錯誤：{type(e).__name__}", ephemeral=True)
            except discord.HTTPException:
                pass


@bot.tree.command(name="weekly", description="立刻執行每週檢查（平常每週日 20:00 自動執行）")
async def weekly_cmd(inter: discord.Interaction):
    if not in_channel(inter):
        return await inter.response.send_message("請在寢室頻道使用。", ephemeral=True)
    if not dorm.name_of(bot.app.db, str(inter.user.id)):
        return await inter.response.send_message("請先用 /join 登記成室友。", ephemeral=True)
    if bot.busy.locked():
        return await inter.response.send_message("上一個任務還在進行，請稍候。", ephemeral=True)
    await inter.response.send_message("好，現在執行每週檢查。", ephemeral=True)
    await bot.start_in_channel("📅 每週檢查（手動）", WEEKLY_GOAL, "系統")


@bot.tree.command(name="status", description="冷氣卡預估、物資、未完成的指派、誰出了多少（不使用 AI）")
async def status_cmd(inter: discord.Interaction):
    if not in_channel(inter):
        return await inter.response.send_message("請在寢室頻道使用。", ephemeral=True)
    await inter.response.defer()
    db = bot.app.db
    ac, sup, sp, opn = await asyncio.to_thread(
        lambda: (dorm.ac_status(db), dorm.supplies(db), dorm.spending(db, 30), dorm.assignments(db, True)))
    e = discord.Embed(title="🏠 寢室狀況", description=dorm.stamp(), color=BLUE)
    if ac.get("known"):
        icon = {"urgent": "🔴", "remind": "🟡", "ok": "🟢"}[ac["urgency"]]
        e.add_field(name=f"{icon} 冷氣卡（預估）", inline=False, value=(
            f"- 現在約 **{ac['estimated_balance_now']} 元**，預估 **{ac['zero_time_estimate']}** 歸零"
            f"（約 {ac['days_left_estimate']:g} 天）\n"
            f"- 最後回報：{ac['last_reading']['time']} {ac['last_reading']['who']} {ac['last_reading']['balance']:g} 元\n"
            f"- 未來幾天每天約 {'、'.join(str(x) for x in ac['daily_cost_next_days'][:5])} 元\n"
            f"-# {ac['weather']['source']}；{ac['calibration']['note']}"))
    else:
        e.add_field(name="❄️ 冷氣卡", value=ac["note"], inline=False)
    rows = []
    for i in sup["items"]:
        d = i["days_left_estimate"]
        icon = "⚪" if d is None else "🔴" if d <= 1 else "🟡" if i["low"] else "🟢"
        rows.append(f"{icon} {i['item']} {i['qty']:g}{i['unit']}" + ("" if d is None else f"　約 {d:g} 天"))
    if sup["not_recorded"]:
        rows.append(f"⚪ 還沒記錄：{'、'.join(sup['not_recorded'])}")
    e.add_field(name="📦 物資（預估還能撐）", value="\n".join(rows)[:1024] or "還沒有紀錄", inline=False)
    if opn:
        e.add_field(name="🙋 未完成的指派", inline=False, value="\n".join(
            f"- {a['assignee']}：{a['task']}（{a['status']}，期限 {a['deadline']}）" for a in opn)[:1024])
    e.add_field(name="💰 最近 30 天出錢", inline=False, value="\n".join(
        f"- {n}：{p['paid']:g} 元（物資 {p['supplies']:g}、冷氣卡 {p['ac_card']:g}）"
        for n, p in sp["per_person"].items())[:1024] or "還沒有紀錄")
    e.set_footer(text="「還能撐幾天」與歸零時間都是依用量與天氣推估的參考值。")
    await inter.followup.send(embed=e)


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    bot.run(SETTINGS.discord_token, log_handler=None)


if __name__ == "__main__":
    main()
