"""
Telegram channel -> MT5 auto trader.
Chalane ka tareeqa: README_URDU.md dekhein.
  - Python se:  python bot.py
  - EXE se:     FxSignalBot.exe par double-click (settings usi folder ki .env file se)
"""
import asyncio
import json
import logging
import os
import re
import shutil
import sys
import time

# ---------- Base folder: exe ho to exe ka folder, warna script ka folder ----------
FROZEN = getattr(sys, "frozen", False)
BASE_DIR = os.path.dirname(sys.executable if FROZEN else os.path.abspath(__file__))
BUNDLE_DIR = getattr(sys, "_MEIPASS", BASE_DIR)
os.chdir(BASE_DIR)          # .env, tg_session, bot.log, trades_state.json sab yahin
ENV_PATH = os.path.join(BASE_DIR, ".env")

from dotenv import load_dotenv  # noqa: E402
from telethon import TelegramClient, events  # noqa: E402

from signal_parser import parse, Signal, resolve  # noqa: E402
from mt5_trader import Trader  # noqa: E402

_handlers = [logging.FileHandler("bot.log", encoding="utf-8")]
if sys.stderr:                      # window (exe) mode mein console nahi hota
    _handlers.append(logging.StreamHandler())
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s",
                    handlers=_handlers)
log = logging.getLogger("bot")


# ---------- .env helpers ----------
def ensure_env_file():
    if os.path.exists(ENV_PATH):
        return
    tpl = os.path.join(BUNDLE_DIR, ".env.example")
    if os.path.exists(tpl):
        shutil.copy(tpl, ENV_PATH)
    else:
        open(ENV_PATH, "w", encoding="utf-8").write("DRY_RUN=true\n")
    print(f"Nayi settings file bani: {ENV_PATH}")


def set_env(key, value):
    """.env mein key=value likh do (pehle se ho to badal do)."""
    ensure_env_file()
    lines = open(ENV_PATH, encoding="utf-8").read().splitlines() if os.path.exists(ENV_PATH) else []
    pat = re.compile(r"^\s*%s\s*=" % re.escape(key))
    for i, ln in enumerate(lines):
        if pat.match(ln):
            lines[i] = f"{key}={value}"
            break
    else:
        lines.append(f"{key}={value}")
    open(ENV_PATH, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    os.environ[key] = str(value)


def env(k, d=""):
    return (os.getenv(k) or d).strip()


def ask(prompt):
    while True:
        v = input(prompt).strip()
        if v:
            return v


def load_cfg():
    return {
        "DRY_RUN": env("DRY_RUN", "true").lower() == "true",
        "MT5_PATH": env("MT5_PATH"),
        "MT5_LOGIN": env("MT5_LOGIN"),
        "MT5_PASSWORD": env("MT5_PASSWORD"),
        "MT5_SERVER": env("MT5_SERVER"),
        "FIXED_LOT": float(env("FIXED_LOT", "0.01")),
        "RISK_PERCENT": float(env("RISK_PERCENT", "0")),
        "MAX_TPS": int(env("MAX_TPS", "3")),
        "REQUIRE_SL": env("REQUIRE_SL", "true").lower() == "true",
        "SYMBOL_SUFFIX": env("SYMBOL_SUFFIX"),
        "SYMBOL_MAP": json.loads(env("SYMBOL_MAP", "{}") or "{}"),
        "SIGNAL_ALIASES": json.loads(env("SIGNAL_ALIASES", "{}") or "{}"),
        "MAX_SPREAD_POINTS": float(env("MAX_SPREAD_POINTS", "0")),
        "MAX_ENTRY_DEVIATION": float(env("MAX_ENTRY_DEVIATION", "0")),
        "FAR_ENTRY_ACTION": env("FAR_ENTRY_ACTION", "PENDING").upper(),
        "SLIPPAGE_POINTS": int(env("SLIPPAGE_POINTS", "20")),
        "MAGIC": int(env("MAGIC", "770011")),
        "COMMAND_APPLIES_TO_ALL": env("COMMAND_APPLIES_TO_ALL", "false").lower() == "true",
    }


def ask_missing_telegram_keys():
    """API ID / hash .env mein na hon to yahin pooch kar save kar do."""
    if not env("TG_API_ID").isdigit() or not env("TG_API_HASH"):
        print("\n=== Telegram API keys chahiye (my.telegram.org > API development tools) ===")
        print("Yeh sirf is computer ki .env file mein save hongi, kahin aur nahi jayengi.\n")
        if not env("TG_API_ID").isdigit():
            v = ask("api_id (sirf number): ")
            while not v.isdigit():
                v = ask("api_id sirf number hota hai, dobara likhein: ")
            set_env("TG_API_ID", v)
        if not env("TG_API_HASH"):
            set_env("TG_API_HASH", ask("api_hash: "))


async def pick_channels(client):
    """TG_CHANNELS khaali ho to channels ki list dikha kar user se chunwao."""
    dialogs = [d async for d in client.iter_dialogs() if d.is_channel or d.is_group]
    print("\n=== Aapke channels / groups ===")
    for i, d in enumerate(dialogs, 1):
        print(f"{i:>3}. {d.name}")
    while True:
        v = ask("\nSignal wale channel ka number likhein (kai hon to comma se, e.g. 3,7): ")
        try:
            idx = [int(x) for x in v.replace(" ", "").split(",")]
            chosen = [dialogs[i - 1] for i in idx]
            break
        except (ValueError, IndexError):
            print("Galat number, dobara try karein.")
    ids = ",".join(str(d.id) for d in chosen)
    set_env("TG_CHANNELS", ids)
    print("Save ho gaya:", ", ".join(d.name for d in chosen))
    return ids


async def main():
    ensure_env_file()
    load_dotenv(ENV_PATH, override=True)
    ask_missing_telegram_keys()
    cfg = load_cfg()

    trader = Trader(cfg)
    client = TelegramClient("tg_session", int(env("TG_API_ID")), env("TG_API_HASH"))
    await client.start()   # pehli dafa phone number + OTP maangega

    if env("LIST_CHATS").lower() == "true" or not env("TG_CHANNELS"):
        await pick_channels(client)
        set_env("LIST_CHATS", "false")

    channels = [c.strip() for c in env("TG_CHANNELS").split(",") if c.strip()]
    chats = [int(c) if c.lstrip("-").isdigit() else c for c in channels]

    @client.on(events.NewMessage(chats=chats))
    async def on_msg(event):
        text = event.raw_text or ""
        if not text.strip():
            return
        log.info("Naya message #%s: %s", event.id, text.replace("\n", " | ")[:200])
        try:
            result = parse(text, cfg["SIGNAL_ALIASES"])
            if isinstance(result, Signal):
                resolve(result)
                log.info("SIGNAL: %s", result)
                trader.open_signal(result, event.id)
            elif result:
                reply_to = event.reply_to_msg_id if event.is_reply else None
                for cmd in result:
                    trader.handle_command(cmd, reply_to)
            else:
                log.info("Signal nahi hai, ignore.")
        except Exception:
            log.exception("Message process karte waqt error")

    log.info("Bot chal raha hai. Channels: %s | DRY_RUN=%s", channels, cfg["DRY_RUN"])
    if cfg["DRY_RUN"]:
        log.info("DRY RUN: koi asal order nahi lagega. Test ke baad .env mein DRY_RUN=false karein.")
    try:
        await client.run_until_disconnected()
    finally:
        await client.disconnect()


def run_forever():
    """Internet / MT5 ka masla aaye to 30 second baad khud dobara start."""
    while True:
        try:
            asyncio.run(main())
            log.warning("Telegram connection band hua, 30 second baad dobara...")
        except SystemExit as e:          # settings ka masla: user ko dikhao aur ruk jao
            print("\nMASLA:", e)
            if FROZEN:
                input("\nEnter dabayein band karne ke liye...")
            raise
        except KeyboardInterrupt:
            print("Bot band kar diya gaya.")
            return
        except Exception:
            log.exception("Error aaya, 30 second baad dobara start hoga")
        time.sleep(30)


if __name__ == "__main__":
    run_forever()
