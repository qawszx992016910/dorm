"""Settings loaded from .env (never commit .env)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _floats(text: str) -> tuple[float, ...]:
    return tuple(float(x) for x in text.split(",") if x.strip())


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "")
    # Free tier is ~20 requests/day per model, so we rotate when one runs out.
    gemini_models: tuple[str, ...] = tuple(m.strip() for m in os.getenv(
        "GEMINI_MODELS", "gemini-3.5-flash,gemini-3-flash-preview,gemini-3.5-flash-lite,gemini-3.1-flash-lite").split(",") if m.strip())
    discord_token: str = os.getenv("DISCORD_TOKEN", "")
    discord_channel_id: str = os.getenv("DISCORD_CHANNEL_ID", "")
    service_account_file: Path = ROOT / os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "secrets/service_account.json")
    sheet_id: str = os.getenv("GOOGLE_SHEET_ID", "")

    # Weather (Open-Meteo, no key). DEMO_FORECAST = comma-separated daily max temps that replace the
    # real forecast (used to demo summer behaviour in winter). Empty = real forecast.
    dorm_lat: str = os.getenv("DORM_LAT", "22.61")
    dorm_lon: str = os.getenv("DORM_LON", "120.57")
    demo_forecast: tuple[float, ...] = _floats(os.getenv("DEMO_FORECAST", ""))

    # Schedules (local time, Taiwan)
    weekly_weekday: int = 6          # Sunday (Monday = 0)
    weekly_hour: int = 20
    daily_ac_hour: int = 22

    # Control limits
    max_manager_steps: int = 9
    max_sub_steps: int = 4
    max_llm_calls_per_task: int = 20
    max_replans: int = 2              # Policy rejections of an assignment proposal per task

    skills_dir: Path = ROOT / "skills"
    soul_path: Path = ROOT / "SOUL.md"
    db_path: Path = ROOT / "data" / "agent.db"
    quota_path: Path = ROOT / "data" / "quota.json"
    schedule_path: Path = ROOT / "data" / "schedule.json"


SETTINGS = Settings()
