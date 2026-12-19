"""Program calculations (no LLM): supplies days left, AC card forecast, fairness numbers, weather.

Every number an agent quotes comes from here. Thresholds are read from the Skill files on every call,
so changing a number in skills/*.md changes behaviour without touching code.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import threading
import time
import urllib.request
from typing import Any

from .config import SETTINGS

_BLOCK = re.compile(r"```(\w+)[ \t]*\n(.*?)```", re.S)


# ── small helpers ──
def num(v: Any, default: float = 0.0) -> float:
    try:
        return float(str(v).replace(",", "").strip())
    except ValueError:
        return default


def now() -> dt.datetime:
    return dt.datetime.now().replace(second=0, microsecond=0)


def today() -> dt.date:
    return dt.date.today()


def stamp(t: dt.datetime | None = None) -> str:
    return (t or now()).strftime("%Y-%m-%d %H:%M")


def parse_time(s: str) -> dt.datetime | None:
    s = str(s).strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(s, fmt)
        except ValueError:
            pass
    return None


def parse_date(s: str) -> dt.date | None:
    t = parse_time(s)
    return t.date() if t else None


# ── Skill blocks ──
def skill_blocks(name: str) -> dict[str, str]:
    path = SETTINGS.skills_dir / f"{name}.md"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    return {m.group(1): m.group(2) for m in _BLOCK.finditer(text)}


def thresholds(name: str) -> dict[str, float]:
    out = {}
    for line in skill_blocks(name).get("thresholds", "").splitlines():
        line = line.split("#", 1)[0].strip()
        if ":" in line:
            k, v = line.split(":", 1)
            out[k.strip()] = num(v)
    return out


def items_table() -> dict[str, dict]:
    """supplies-rules `items` block: name -> {unit, daily, conv{word: factor}}."""
    out = {}
    for line in skill_blocks("supplies-rules").get("items", "").splitlines():
        if ":" not in line:
            continue
        name, rest = line.split(":", 1)
        parts = [p.strip() for p in rest.split("|")]
        conv = {}
        if len(parts) > 2 and parts[2]:
            for c in parts[2].split(","):
                if "=" in c:
                    w, f = c.split("=", 1)
                    conv[w.strip()] = num(f)
        out[name.strip()] = {"unit": parts[0], "daily": num(parts[1]) if len(parts) > 1 else 0.0, "conv": conv}
    return out


# ── people ──
def roommates(db) -> list[dict]:
    return [{"id": r["Discord ID"].strip(), "name": r["名稱"].strip()} for r in db.rows("室友") if r["名稱"].strip()]


def names(db) -> list[str]:
    return [m["name"] for m in roommates(db)]


def id_of(db, name: str) -> str | None:
    return next((m["id"] for m in roommates(db) if m["name"] == name), None)


def name_of(db, discord_id: str) -> str | None:
    return next((m["name"] for m in roommates(db) if m["id"] == str(discord_id)), None)


# ── weather ──
_wx_lock = threading.Lock()
_wx_cache: dict[str, Any] = {}


def forecast() -> dict:
    """Daily max temperatures for the next 7 days. DEMO_FORECAST in .env replaces the real forecast."""
    dates = [(today() + dt.timedelta(days=i)).isoformat() for i in range(7)]
    if SETTINGS.demo_forecast:
        temps = list(SETTINGS.demo_forecast)[:7]
        return {"source": "模擬夏天天氣（展示用，DEMO_FORECAST）", "dates": dates[:len(temps)], "max_temps": temps}
    with _wx_lock:
        hit = _wx_cache.get("fc")
        if hit and time.time() - hit[0] < 1800:
            return hit[1]
        url = (f"https://api.open-meteo.com/v1/forecast?latitude={SETTINGS.dorm_lat}&longitude={SETTINGS.dorm_lon}"
               "&daily=temperature_2m_max&timezone=Asia%2FTaipei&forecast_days=7")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "dorm-supplies-agent"})
            with urllib.request.urlopen(req, timeout=15) as r:
                d = json.loads(r.read().decode("utf-8"))["daily"]
            out = {"source": "Open-Meteo 天氣預報", "dates": d["time"], "max_temps": [float(t) for t in d["temperature_2m_max"]]}
        except Exception as e:  # noqa: BLE001
            out = {"source": "無法取得天氣預報", "dates": [], "max_temps": [], "error": type(e).__name__}
        _wx_cache["fc"] = (time.time(), out)
        return out


def today_max_temp() -> float | None:
    t = forecast()["max_temps"]
    return t[0] if t else None


# ── supplies ──
def supplies(db) -> dict:
    table, th = items_table(), thresholds("supplies-rules")
    remind = th.get("remind_days", 3)
    out, seen = [], set()
    for r in db.rows("物資"):
        item = r["品項"].strip()
        seen.add(item)
        qty = num(r["數量"])
        info = table.get(item)
        daily = info["daily"] if info and info["daily"] > 0 else None
        days = None if daily is None else round(qty / daily, 1)
        out.append({"item": item, "qty": qty, "unit": r["單位"] or (info or {}).get("unit", ""),
                    "daily_use": daily, "days_left_estimate": days,
                    "low": days is not None and days <= remind, "updated": r["更新時間"], "by": r["更新者"]})
    out.sort(key=lambda x: (x["days_left_estimate"] is None, x["days_left_estimate"] or 0))
    return {"items": out, "remind_days": remind,
            "not_recorded": [n for n in table if n not in seen],
            "note": "還能撐幾天＝數量 ÷ 每天大約用量（supplies-rules），是預估"}


# ── AC card ──
def ac_records(db) -> list[dict]:
    recs = []
    for r in db.rows("冷氣卡"):
        t = parse_time(r["時間"])
        if t is None:
            continue
        recs.append({"time": t, "kind": r["類型"], "amount": num(r["金額"]), "balance": num(r["餘額"], -1),
                     "who": r["誰"], "temp": num(r["當天最高溫"], 0) or None})
    recs.sort(key=lambda x: x["time"])
    return [x for x in recs if x["balance"] >= 0]


def _daily_cost(temp: float | None, th: dict, scale: float) -> float:
    base_t = th.get("ac_base_temp", 26)
    t = base_t if temp is None else temp
    return max(0.5, (th.get("ac_base_per_day", 4) + th.get("ac_per_degree", 4.5) * max(0.0, t - base_t)) * scale)


def ac_calibration(recs: list[dict], th: dict) -> tuple[float, int]:
    """Compare real consumption between consecutive readings with the Skill formula -> scale factor."""
    actual = model = 0.0
    n = 0
    for a, b in zip(recs, recs[1:]):
        days = (b["time"] - a["time"]).total_seconds() / 86400
        if days < 0.25:
            continue
        used = a["balance"] + (b["amount"] if b["kind"] == "儲值" else 0) - b["balance"]
        if used < 0:
            continue  # balance went up without a top-up record: not usable (Policy asks about it)
        temps = [x for x in (a["temp"], b["temp"]) if x]
        temp = sum(temps) / len(temps) if temps else None
        actual += used
        model += _daily_cost(temp, th, 1.0) * days
        n += 1
    if n < 2 or model <= 0:
        return 1.0, n
    return max(0.3, min(3.0, actual / model)), n


def ac_status(db) -> dict:
    th = thresholds("supplies-rules")
    recs = ac_records(db)
    if not recs:
        return {"known": False, "note": "還沒有任何冷氣卡餘額回報，請看讀卡機後回報（例：冷氣卡剩 300）"}
    last = recs[-1]
    scale, n = ac_calibration(recs, th)
    fc = forecast()
    temps = fc["max_temps"] or [last["temp"] or th.get("ac_base_temp", 26)]
    t_now = now()

    def temp_on(day_index: int) -> float:
        return temps[min(day_index, len(temps) - 1)]

    # balance now = last reading minus estimated use since then (using that day's temperature)
    elapsed = max(0.0, (t_now - last["time"]).total_seconds() / 86400)
    est_now = last["balance"] - _daily_cost(last["temp"] or temp_on(0), th, scale) * elapsed

    remaining, days_left, i = est_now, 0.0, 0
    frac = 1 - (t_now.hour + t_now.minute / 60) / 24
    while remaining > 0 and i < 60:
        daily = _daily_cost(temp_on(i), th, scale)
        need = daily * frac
        if remaining <= need:
            days_left += remaining / daily
            remaining = 0
            break
        remaining -= need
        days_left += frac
        frac, i = 1.0, i + 1
    zero = t_now + dt.timedelta(days=days_left)
    urgency = ("urgent" if days_left <= th.get("ac_urgent_days", 1)
               else "remind" if days_left <= th.get("ac_remind_days", 2) else "ok")
    return {
        "known": True, "estimate": True,
        "last_reading": {"time": stamp(last["time"]), "balance": last["balance"], "who": last["who"], "kind": last["kind"]},
        "estimated_balance_now": round(max(est_now, 0)),
        "days_left_estimate": round(days_left, 1),
        "zero_time_estimate": zero.strftime("%Y-%m-%d %H:00"),
        "urgency": urgency,
        "daily_cost_next_days": [round(_daily_cost(temp_on(d), th, scale)) for d in range(min(7, len(temps)))],
        "weather": {"source": fc["source"], "max_temps": temps[:7]},
        "calibration": {"scale": round(scale, 2), "intervals": n,
                        "note": "依過去回報校正" if n >= 2 else "回報資料不足，用 Skill 預設值，預估較不準"},
        "suggest_topup": th.get("ac_topup_amount", 400),
        "note": "可能已經歸零斷電" if est_now <= 0 else "",
    }


# ── ledger / fairness ──
def ledger(db, days: int | None = None) -> list[dict]:
    since = today() - dt.timedelta(days=days) if days else None
    out = []
    for r in db.rows("帳本"):
        d = parse_date(r["日期"])
        if d is None or (since and d < since):
            continue
        out.append({"id": r["編號"], "date": d.isoformat(), "who": r["誰付"], "item": r["品項"], "qty": num(r["數量"]),
                    "unit": r["單位"], "amount": num(r["金額"]), "category": r["類別"]})
    return out


def spending(db, days: int = 30) -> dict:
    rows = ledger(db, days)
    per = {n: {"paid": 0.0, "supplies": 0.0, "ac_card": 0.0, "entries": 0} for n in names(db)}
    for r in rows:
        p = per.setdefault(r["who"], {"paid": 0.0, "supplies": 0.0, "ac_card": 0.0, "entries": 0})
        p["paid"] += r["amount"]
        p["ac_card" if r["category"] == "冷氣卡" else "supplies"] += r["amount"]
        p["entries"] += 1
    return {"days": days, "per_person": per, "total": sum(r["amount"] for r in rows),
            "recent": sorted(rows, key=lambda r: r["date"], reverse=True)[:10]}


def unavailable(db, start: dt.date | None = None, end: dt.date | None = None) -> list[dict]:
    """Unavailable periods that overlap [start, end] (default: from today on)."""
    start = start or today()
    end = end or dt.date(2100, 1, 1)
    out = []
    for r in db.rows("不方便期間"):
        a, b = parse_date(r["開始"]), parse_date(r["結束"])
        if a and b and a <= end and b >= start:
            out.append({"who": r["誰"], "start": a.isoformat(), "end": b.isoformat(), "reason": r["原因"]})
    return out


def assignments(db, open_only: bool = False) -> list[dict]:
    out = []
    for r in db.rows("指派"):
        a = {"id": r["編號"], "task": r["事項"], "kind": r["類型"], "assignee": r["指派給"], "reason": r["理由"],
             "deadline": r["期限"], "status": r["狀態"], "note": r["備註"], "created": r["建立時間"]}
        if not open_only or a["status"] in ("待回覆", "接受"):
            out.append(a)
    return out


def streak(db) -> tuple[str | None, int]:
    """Who did the most recent accepted/completed assignments, and how many in a row."""
    done = [a for a in assignments(db) if a["status"] in ("接受", "完成")]
    done.sort(key=lambda a: a["created"])
    if not done:
        return None, 0
    who, n = done[-1]["assignee"], 0
    for a in reversed(done):
        if a["assignee"] != who:
            break
        n += 1
    return who, n


def fairness(db, exclude: list[str] | None = None, until: dt.date | None = None) -> dict:
    th = thresholds("fairness-rules")
    win, band = int(th.get("window_days", 30)), th.get("tie_band", 100)
    exclude = exclude or []
    sp = spending(db, win)
    trips: dict[str, set] = {}
    for r in ledger(db, win):
        trips.setdefault(r["who"], set()).add(r["date"])
    unav = unavailable(db, today(), until or today())
    last_who, last_n = streak(db)
    people = []
    for n in names(db):
        blocked = [u for u in unav if u["who"] == n]
        people.append({"name": n, "paid": round(sp["per_person"].get(n, {}).get("paid", 0)),
                       "trips": len(trips.get(n, set())),
                       "streak": last_n if n == last_who else 0,
                       "unavailable": blocked, "refused_this_time": n in exclude,
                       "available": not blocked and n not in exclude})
    cands = sorted([p for p in people if p["available"]], key=lambda p: (p["paid"], p["trips"]))
    suggested = None
    if cands:
        suggested = cands[0]
        if len(cands) > 1 and cands[1]["paid"] - cands[0]["paid"] <= band and cands[1]["trips"] < cands[0]["trips"]:
            suggested = cands[1]
        over = [p for p in cands if p["streak"] < th.get("max_consecutive", 2)]
        if suggested["streak"] >= th.get("max_consecutive", 2) and over:
            suggested = over[0]
    return {"window_days": win, "tie_band": band, "max_consecutive": int(th.get("max_consecutive", 2)),
            "people": people, "suggested": suggested["name"] if suggested else None,
            "rule": f"最近 {win} 天出錢最少的人優先；差距 {band:g} 元以內比跑腿次數；同一人最多連續 "
                    f"{int(th.get('max_consecutive', 2))} 次；不方便或這次已拒絕的人不能指派"}


def weekly_summary(db) -> dict:
    th = thresholds("weekly-report")
    within = th.get("list_within_days", 7)
    sup = supplies(db)
    soon = [i for i in sup["items"] if i["days_left_estimate"] is not None and i["days_left_estimate"] <= within]
    return {"ac": ac_status(db), "supplies_running_out": soon, "not_recorded": sup["not_recorded"],
            "open_assignments": assignments(db, open_only=True), "within_days": within}
