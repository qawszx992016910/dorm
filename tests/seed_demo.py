"""Fill the sheet with a simulated SUMMER history for the demo (it is winter now, the AC is barely used).

Uses the first two roommates registered with /join (A = 1st, B = 2nd). Story the data tells:
  - A topped up the AC card 11 days ago and bought supplies twice -> A paid much more in the last 30 days
  - A did the last 2 assignments in a row (= the consecutive limit)
  - the AC card was last read 8 hours ago at 93 元; at ~40 元/day it runs out in about 2 days
  - hand soap is almost gone
So "這週誰去儲值？" should point to B, and A cannot be picked again without a reason.

    python -m tests.seed_demo --reset            # needs two roommates who used /join
    python -m tests.seed_demo --reset --placeholder   # no roommates yet: adds 小明 / 小華 (cannot press buttons)

Set DEMO_FORECAST in .env (e.g. 34,35,35,34,33,35,36) so the forecast matches the summer data.
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys

from agent import dorm
from agent.config import SETTINGS

DATA_TABLES = ["物資", "物資異動", "帳本", "冷氣卡", "指派", "不方便期間"]


def seed(db, placeholder: bool = False) -> tuple[str, str]:
    mates = dorm.names(db)
    if len(mates) < 2:
        if not placeholder:
            raise SystemExit("需要兩位室友先在 Discord 用 /join 登記（或加 --placeholder 先用假名字）。")
        db.append("室友", [{"Discord ID": f"demo-{i}", "名稱": n, "加入日期": dorm.today().isoformat()}
                           for i, n in enumerate(["小明", "小華"][len(mates):], start=1 + len(mates))])
        mates = dorm.names(db)
    A, B = mates[0], mates[1]
    now = dorm.now()

    def at(days: float, hour: int | None = None) -> dt.datetime:
        t = now - dt.timedelta(days=days)
        return t.replace(hour=hour, minute=0) if hour is not None else t

    def d(days: float) -> str:
        return at(days).date().isoformat()

    db.append("冷氣卡", [
        {"時間": dorm.stamp(at(11, 20)), "類型": "儲值", "金額": 400, "餘額": 520, "誰": A, "當天最高溫": 34},
        {"時間": dorm.stamp(at(8, 21)), "類型": "餘額回報", "金額": "", "餘額": 400, "誰": B, "當天最高溫": 35},
        {"時間": dorm.stamp(at(5, 21)), "類型": "餘額回報", "金額": "", "餘額": 280, "誰": A, "當天最高溫": 34},
        {"時間": dorm.stamp(at(2, 22)), "類型": "餘額回報", "金額": "", "餘額": 160, "誰": B, "當天最高溫": 35},
        {"時間": dorm.stamp(at(1 / 3)), "類型": "餘額回報", "金額": "", "餘額": 93, "誰": A, "當天最高溫": 34},
    ])
    db.append("帳本", [
        {"編號": "S-01", "日期": d(40), "誰付": B, "品項": "冷氣卡儲值", "數量": 1, "單位": "次", "金額": 400, "類別": "冷氣卡", "確認者": B},
        {"編號": "S-02", "日期": d(11), "誰付": A, "品項": "冷氣卡儲值", "數量": 1, "單位": "次", "金額": 400, "類別": "冷氣卡", "確認者": A},
        {"編號": "S-03", "日期": d(9), "誰付": A, "品項": "抽取式衛生紙", "數量": 6, "單位": "包", "金額": 129, "類別": "物資", "確認者": A},
        {"編號": "S-04", "日期": d(7), "誰付": B, "品項": "捲筒衛生紙", "數量": 12, "單位": "捲", "金額": 159, "類別": "物資", "確認者": B},
        {"編號": "S-05", "日期": d(5), "誰付": A, "品項": "垃圾袋", "數量": 30, "單位": "個", "金額": 59, "類別": "物資", "確認者": A},
        {"編號": "S-06", "日期": d(3), "誰付": B, "品項": "洗手乳", "數量": 1, "單位": "瓶", "金額": 89, "類別": "物資", "確認者": B},
    ])
    st = dorm.stamp(at(0.5))
    db.append("物資", [
        {"品項": "抽取式衛生紙", "數量": 2, "單位": "包", "更新時間": st, "更新者": A},
        {"品項": "捲筒衛生紙", "數量": 4, "單位": "捲", "更新時間": st, "更新者": B},
        {"品項": "垃圾袋", "數量": 20, "單位": "個", "更新時間": st, "更新者": A},
        {"品項": "洗手乳", "數量": 0.1, "單位": "瓶", "更新時間": st, "更新者": B},
        {"品項": "浴廁清潔劑", "數量": 0.5, "單位": "瓶", "更新時間": st, "更新者": B},
    ])
    db.append("指派", [
        {"編號": "A-demo1", "事項": "冷氣卡儲值 400 元", "類型": "冷氣卡儲值", "指派給": A, "理由": "（範例）",
         "期限": dorm.stamp(at(10, 22)), "狀態": "完成", "備註": "", "建立時間": dorm.stamp(at(12, 20)), "更新時間": dorm.stamp(at(11, 20))},
        {"編號": "A-demo2", "事項": "買抽取式衛生紙 1 串", "類型": "買物資", "指派給": A, "理由": "（範例）",
         "期限": dorm.stamp(at(8, 22)), "狀態": "完成", "備註": "", "建立時間": dorm.stamp(at(10, 20)), "更新時間": dorm.stamp(at(9, 20))},
    ])
    return A, B


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true", help="先清空資料表（室友表保留）")
    ap.add_argument("--placeholder", action="store_true")
    args = ap.parse_args()
    from agent.sheets import SheetsDB
    db = SheetsDB(str(SETTINGS.service_account_file), SETTINGS.sheet_id)
    db.ensure_tables()
    if args.reset:
        for t in DATA_TABLES:
            db.clear(t)
    A, B = seed(db, args.placeholder)
    ac = dorm.ac_status(db)
    fair = dorm.fairness(db)
    print(f"seeded: A={A}, B={B}")
    print(f"weather: {ac['weather']['source']} {ac['weather']['max_temps']}")
    print(f"AC: now ~{ac['estimated_balance_now']} 元, zero ~{ac['zero_time_estimate']} ({ac['urgency']}), "
          f"calibration {ac['calibration']}")
    print(f"fairness suggests: {fair['suggested']}; " + "; ".join(
        f"{p['name']} paid {p['paid']} trips {p['trips']} streak {p['streak']}" for p in fair["people"]))
    if not SETTINGS.demo_forecast:
        print("提醒：.env 沒有設定 DEMO_FORECAST，預估會用真實（冬天）天氣。")


if __name__ == "__main__":
    main()
