"""Check that Gemini, Discord, Google Sheets and Open-Meteo are reachable with the values in .env.

Never prints secrets. Gemini is checked by listing models (does not use generate quota).
Sheets: writes a test value to a temporary worksheet, reads it back, then deletes the worksheet.

    python -m tests.check_connections
"""
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
ENV = dotenv_values(ROOT / ".env")
results: list[tuple[str, bool, str]] = []


def report(name: str, ok: bool, detail: str) -> None:
    results.append((name, ok, detail))
    print(("OK   " if ok else "FAIL ") + name + " - " + detail)


def discord_get(path: str) -> dict | list:
    req = urllib.request.Request("https://discord.com/api/v10" + path,
                                 headers={"Authorization": "Bot " + (ENV.get("DISCORD_TOKEN") or ""),
                                          "User-Agent": "DiscordBot (connection-check, 1.0)"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def check_discord() -> None:
    try:
        me = discord_get("/users/@me")
        report("Discord bot login", True, f"bot name: {me.get('username')}")
    except urllib.error.HTTPError as e:
        report("Discord bot login", False, f"HTTP {e.code} (401 = token is wrong)")
        return
    ch_id = ENV.get("DISCORD_CHANNEL_ID") or ""
    try:
        ch = discord_get(f"/channels/{ch_id}")
        report("Discord channel", True, f"#{ch.get('name')} (bot can see it)")
    except urllib.error.HTTPError as e:
        report("Discord channel", False, f"HTTP {e.code} (404 = wrong ID; 403 = bot not in server or no access)")
        return


def check_gemini() -> None:
    try:
        from google import genai
        client = genai.Client(api_key=ENV.get("GEMINI_API_KEY"))
        names = {m.name.split("/")[-1] for m in client.models.list()}
        wanted = [m.strip() for m in (ENV.get("GEMINI_MODELS") or "").split(",") if m.strip()]
        have = [m for m in wanted if m in names]
        missing = [m for m in wanted if m not in names]
        report("Gemini key", True, f"key works; models available {len(have)}/{len(wanted)}"
               + (f"; missing: {', '.join(missing)}" if missing else ""))
    except Exception as e:  # noqa: BLE001
        report("Gemini key", False, type(e).__name__ + ": " + str(e)[:150])


def check_sheets() -> None:
    try:
        import gspread
        key_file = ROOT / (ENV.get("GOOGLE_SERVICE_ACCOUNT_FILE") or "")
        gc = gspread.service_account(filename=str(key_file))
        sh = gc.open_by_key(ENV.get("GOOGLE_SHEET_ID") or "")
        report("Sheets open", True, f"spreadsheet: {sh.title}")
    except Exception as e:  # noqa: BLE001
        name = type(e).__name__
        hint = " (share the sheet with the service account email as Editor; check the sheet ID)" \
            if "Permission" in name or "NotFound" in name or "APIError" in name else ""
        report("Sheets open", False, name + ": " + str(e)[:150] + hint)
        return
    ws = None
    try:
        ws = sh.add_worksheet(title="_connection_test", rows=2, cols=2)
        stamp = f"test {time.strftime('%H:%M:%S')}"
        ws.update_acell("A1", stamp)
        back = ws.acell("A1").value
        report("Sheets write -> read back", back == stamp, f"wrote '{stamp}', read '{back}'")
    except Exception as e:  # noqa: BLE001
        report("Sheets write -> read back", False, type(e).__name__ + ": " + str(e)[:150])
    finally:
        if ws is not None:
            try:
                sh.del_worksheet(ws)
            except Exception:  # noqa: BLE001
                pass


def check_weather() -> None:
    lat, lon = ENV.get("DORM_LAT") or "22.61", ENV.get("DORM_LON") or "120.57"
    url = ("https://api.open-meteo.com/v1/forecast?latitude=" + lat + "&longitude=" + lon
           + "&daily=temperature_2m_max&timezone=Asia%2FTaipei&forecast_days=7")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "connection-check"}), timeout=15) as r:
            d = json.loads(r.read().decode("utf-8"))["daily"]
        temps = ", ".join(f"{t:g}" for t in d["temperature_2m_max"])
        report("Open-Meteo forecast", True, f"next 7 days max temp: {temps}")
    except Exception as e:  # noqa: BLE001
        report("Open-Meteo forecast", False, type(e).__name__ + ": " + str(e)[:150])


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    check_discord()
    check_gemini()
    check_sheets()
    check_weather()
    print(f"\n{sum(ok for _, ok, _ in results)}/{len(results)} passed")
    sys.exit(0 if all(ok for _, ok, _ in results) else 1)
