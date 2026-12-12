"""
AutoPips - window wala version (CustomTkinter dark UI, halka: 1GB RAM VPS ke liye theek).
Status cards, aaj ke trades, log, Start / Stop / Settings.
"""
import asyncio
import datetime as dt
import logging
import os
import queue
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

if "--swaptest" in sys.argv:
    # CI check: update wali exe-badli sach mein hoti hai ya nahi
    import shutil
    from updater import swap_and_restart
    _new = sys.executable + ".new"
    shutil.copy(sys.executable, _new)
    swap_and_restart(_new, "--selftest")
    os._exit(0)

if "--selftest" in sys.argv:
    # CI check: exe ke andar zaroori packages hain ya nahi. Natija selftest.txt mein.
    _out = []
    for _m in ("MetaTrader5", "numpy", "telethon", "customtkinter", "dotenv", "certifi", "qrcode", "neonize.client"):
        try:
            __import__(_m)
            _out.append(f"OK {_m}")
        except Exception as _e:
            _out.append(f"FAIL {_m}: {type(_e).__name__}: {_e}")
    _dir = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__))
    try:   # HTTPS check: GitHub se rules file aati hai ya nahi
        import urllib.request
        from net import urlopen
        urlopen(urllib.request.Request("https://raw.githubusercontent.com/Cortexai88/Telegram-bot/main/rules.json",
                                       headers={"User-Agent": "FxSignalBot"}), timeout=20).read()
        _out.append("OK https")
    except Exception as _e:
        _out.append(f"FAIL https: {_e}")
    open(os.path.join(_dir, "selftest.txt"), "w").write("\n".join(_out))
    sys.exit(1 if any(x.startswith("FAIL") for x in _out) else 0)

if os.name == "nt" and getattr(sys, "frozen", False):
    # Sirf EK app chale: do app ek saath chalein to Telegram session lock hota hai aur orders double ho sakte hain.
    # Har folder ki apni app: alag folder = alag .env, tg_session, MT5 (do MT5 / do channels ke liye do folders).
    # Usi folder mein doosri copy (ya update ke baad nayi exe) purani ke band hone ka intezar karti hai.
    import ctypes, hashlib
    _k32 = ctypes.windll.kernel32
    _MUTEX_NAME = "Local\\FxSignalBot_single_instance_" + hashlib.md5(
        os.path.dirname(os.path.abspath(sys.executable)).lower().encode("utf-8")).hexdigest()[:12]
    for _i in range(20):                       # update ke baad purani app band hone tak thora intezar
        _MUTEX = _k32.CreateMutexW(None, False, _MUTEX_NAME)
        if _k32.GetLastError() != 183:         # 183 = ERROR_ALREADY_EXISTS
            break
        _k32.CloseHandle(_MUTEX)
        time.sleep(1)
    else:
        ctypes.windll.user32.MessageBoxW(None, "AutoPips is already running from this folder.\n\nOnly one copy per folder. For a 2nd MT5, put the exe in another folder. "
                                         "Check the taskbar or Task Manager.", "AutoPips", 0x40)
        sys.exit(0)

import customtkinter as ctk

import bot  # noqa: F401  (.env helpers, config, base folder)
from bot import ENV_PATH, ensure_env_file, set_env, env, load_cfg, log
from dotenv import load_dotenv
import backup
if backup.apply_pending(bot.BASE_DIR):        # "Restore backup" ke baad: purani settings + Telegram login
    load_dotenv(ENV_PATH, override=True)
from telethon import TelegramClient, events

import alerts
import re
from signal_parser import parse, Signal, resolve, signal_number, followup_action, detect_setup, is_risky, is_complete, \
    valid_only, followup_numbers
from setups import setup_stats
from mt5_trader import MultiTrader, MT5NotReady
from rules import Rules
import updater
from cloudsync import CloudSync
from news import News
from storage import load_json, save_json
from version import VERSION
from wa_reader import WhatsAppReader, TITLE as WA_TITLE

# ---------- Theme ----------
BG = "#0d1117"
CARD = "#161b22"
CARD2 = "#1c2230"
BORDER = "#262d3a"
TEXT = "#e6edf3"
MUTED = "#8b949e"
GREEN = "#2ea043"
GREEN_H = "#3fb950"
RED = "#da3633"
RED_H = "#f85149"
AMBER = "#d29922"
BLUE = "#388bfd"
GREY = "#6e7681"
FONT = "Segoe UI"
MONO = "Consolas"

ctk.set_appearance_mode("dark")
RETRY_SECONDS = 30
HISTORY_LIMIT = 500


class QueueLog(logging.Handler):
    def __init__(self, q):
        super().__init__()
        self.q = q
        self.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))

    def emit(self, record):
        self.q.put((record.levelno, self.format(record)))


class BotEngine:
    """Telegram + MT5 ko alag thread mein chalata hai, taake window atke nahi."""

    def __init__(self, app):
        self.app = app
        self.loop = None
        self.client = None
        self.trader = None
        self.thread = None
        self.running = False
        self.tg_status = "Off"
        self.channel_names = "-"
        self.started_at = 0.0
        # Channel messages EK EK kar ke, aane ki tarteeb mein (signal pehle, phir uska "#36 invalid").
        self.msg_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="msg")
        self.check_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="checks")
        self.process = None              # _run() ka message handler (WhatsApp bhi isi se guzarta hai)
        self.wa_queue = []               # bot abhi tayyar nahi: WhatsApp messages yahan intezar karein

    def wa_backfill(self, text, sid, since):
        """Purana WhatsApp message: Telegram backfill jaisa (entry/TP 'since' ke baad lag chuka ho to skip)."""
        proc = self.process
        if proc is None:
            log.warning("WhatsApp backfill skipped: bot not running.")
            return
        self.msg_pool.submit(proc, text, f"wa{sid}", WA_TITLE, None, since, True)

    def wa_message(self, text, sid, edited=False):
        """WhatsApp channel (E Class) ka message: bilkul Telegram message ki tarah process."""
        if edited:
            p = parse(text, {})
            if not (isinstance(p, Signal) and is_complete(p) and signal_number(text)):
                return
        mid = f"wa{sid}" + (f"e{int(time.time())}" if edited else "")
        when = dt.datetime.now(dt.timezone.utc)
        proc = self.process
        if proc is None:
            self.wa_queue.append((text, mid, when))
            log.warning("WhatsApp message kept until the bot is running (%d waiting).", len(self.wa_queue))
            return
        self.msg_pool.submit(proc, text, mid, WA_TITLE, None, when, False)

    def status_text(self):
        """Telegram ka asal haal (client andar se reconnect kar raha ho to 'Connected' mat dikhao)."""
        st = self.tg_status
        c = self.client
        if st == "Connected" and c is not None:
            try:
                if not c.is_connected():
                    return "Reconnecting to Telegram..."
            except Exception:
                pass
        return st

    # GUI thread se jawab mangwane ke liye (phone, OTP, channel chunna)
    def ask_gui(self, fn):
        box, done = {}, threading.Event()
        prev_status = self.tg_status
        self.tg_status = "Telegram login needed (see popup on VPS)"
        log.warning("Telegram login needed: answer the popup window on the VPS.")

        def run():
            try:
                box["v"] = fn()
            finally:
                done.set()
        self.app.ui(run)
        while not done.wait(1):
            if not self.running:               # Stop / Restart dabaya: popup ka intezar mat karo
                self.tg_status = prev_status
                raise SystemExit("Stopped while waiting for Telegram login.")
        self.tg_status = prev_status
        if box.get("v") in (None, ""):
            raise SystemExit("Login cancelled.")
        return box["v"]

    def start(self):
        if self.running or (self.thread and self.thread.is_alive()):
            return
        self.running = True
        self.started_at = time.time()
        self.thread = threading.Thread(target=self._thread_main, daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False
        loop, client = self.loop, self.client
        if loop and client and loop.is_running():
            asyncio.run_coroutine_threadsafe(client.disconnect(), loop)

    def restart(self):
        """Stop karo, thread khatam hone ka intezar, phir Start."""
        self.stop()

        def wait_then_start():
            if self.thread:
                self.thread.join(timeout=30)
            if self.thread and self.thread.is_alive():
                # Purana Telegram thread band nahi hua (session lock): poori app dobara kholo
                log.warning("Bot did not stop cleanly, restarting the whole app...")
                relaunch_app()            # kisi bhi thread se chal jata hai (GUI ka intezar nahi)
                return
            log.info("Starting the bot again...")
            self.start()               # seedha (Tk after() background thread se kabhi chalta hi nahi tha)
        threading.Thread(target=wait_then_start, daemon=True).start()

    def _thread_main(self):
        # Is thread ka apna EK event loop, jo bot band hone tak chalta hai.
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        try:
            while self.running:
                try:
                    self.loop.run_until_complete(self._run())
                except SystemExit as e:
                    if self.running:
                        log.error("Stopped: %s", e)
                        self.running = False
                        self.app.ui(lambda m=str(e): self.app.info("Bot stopped", m))
                except MT5NotReady as e:      # MT5 abhi khula / logged in nahi: bot chalta rahe, dobara try
                    self.tg_status = "Waiting for MT5..."
                    log.warning("%s Retrying in 30 seconds.", e)
                    alerts.alert(f"MT5 not ready: {e}", key="mt5notready", every=1800)
                except Exception:
                    log.exception("Error, retrying in 30 seconds")
                finally:
                    if self.tg_status != "Waiting for MT5...":
                        self.tg_status = "Off"
                    if self.running and not getattr(self, "tg_down_since", None):
                        self.tg_down_since = time.time()
                    self._cleanup()
                if self.running and self.tg_status != "Waiting for MT5...":
                    log.info("Telegram connection lost, reconnecting in 30 seconds...")
                for _ in range(RETRY_SECONDS):  # ruk kar dobara (agar Stop nahi dabaya)
                    if not self.running:
                        break
                    threading.Event().wait(1)
        finally:
            self._cleanup()
            try:
                self.loop.run_until_complete(self.loop.shutdown_asyncgens())
            except Exception:
                pass
            self.loop.close()
            self.loop = None
            self.tg_status = "Off"
            log.info("Bot stopped.")

    def _cleanup(self):
        """Purana Telegram client poori tarah band karo, taake us ke background kaam
        band loop par na chalein ("Event loop is closed" error isi se aata tha)."""
        self.process = None
        client, self.client = self.client, None
        if client is not None:
            try:
                self.loop.run_until_complete(asyncio.wait_for(client.disconnect(), 10))
            except Exception:
                pass
        pending = [t for t in asyncio.all_tasks(self.loop) if not t.done()]
        for t in pending:
            t.cancel()
        if pending:
            try:
                self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception:
                pass
        if self.trader:
            self.trader.shutdown()

    @staticmethod
    def channel_lot(chan):
        """Settings: har channel ka apna lot (LOT_ECLASS / LOT_DFC). Khaali = aam lot."""
        try:
            v = float(env(f"LOT_{chan}", "") or 0)
        except ValueError:
            return None
        return v if v > 0 else None

    async def _qr_login(self):
        """Login bina code ke: phone ke Telegram se QR scan (Settings > Devices > Link Desktop Device).
        'Use phone code instead' dabane par purana phone + code wala tareeqa."""
        await self.client.connect()
        if await self.client.is_user_authorized():
            return
        from telethon.errors import SessionPasswordNeededError
        self.app.qr_choice = None
        self.tg_status = "Telegram login needed (scan QR on VPS)"
        log.warning("Telegram login needed: scan the QR code on the VPS with your phone's Telegram app.")
        try:
            qr = await self.client.qr_login()
            log.info("QR shown (valid %ss). Phone: Telegram > Settings > Devices > Link Desktop Device. "
                     "Also on the web dashboard.", int(qr.expires.timestamp() - time.time()))
            sync = getattr(self.app, "sync", None)
            while self.running:
                self.app.ui(lambda u=qr.url: self.app.show_qr(u))
                if sync:                       # web dashboard par bhi (PC/laptop par khol kar phone se scan)
                    sync.set_qr(qr.url, qr.expires.timestamp())
                try:
                    await qr.wait(timeout=5)
                    log.info("Telegram login OK (QR).")
                    break
                except asyncio.TimeoutError:
                    if self.app.qr_choice in ("phone", "cancel"):
                        break
                    if qr.expires.timestamp() - time.time() < 5:
                        await qr.recreate()
                except SessionPasswordNeededError:
                    pw = self.ask_gui(lambda: self.app.ask_text(
                        "Telegram login", "Your Telegram 2-step verification password", secret=True))
                    await self.client.sign_in(password=pw)
                    log.info("Telegram login OK (QR + password).")
                    break
        except Exception as e:
            log.warning("QR login error: %s", e)
            raise
        finally:
            self.app.ui(self.app.close_qr)
            if getattr(self.app, "sync", None):
                self.app.sync.set_qr(None)
        if self.app.qr_choice == "cancel":
            raise SystemExit("Login cancelled.")
        self.tg_status = "Connecting to Telegram..."

    @staticmethod
    def _code_where(t):
        """Telegram ne code kahan bheja (SentCodeType...) -> aam alfaaz."""
        n = type(t).__name__ if t is not None else "None"
        return {"SentCodeTypeApp": "your Telegram app (chat named 'Telegram', on any logged-in device)",
                "SentCodeTypeSms": "SMS", "SentCodeTypeCall": "a phone call",
                "SentCodeTypeFlashCall": "a missed call (last digits of the number)",
                "SentCodeTypeMissedCall": "a missed call (last digits of the number)",
                "SentCodeTypeEmailCode": "your login email", "SentCodeTypeFragmentSms": "Fragment (fragment.com)",
                "SentCodeTypeFirebaseSms": "SMS", "SentCodeTypeSmsWord": "SMS (a word)",
                "SentCodeTypeSmsPhrase": "SMS (a phrase)",
                "SentCodeTypeSetUpEmailRequired": "nowhere yet: Telegram wants a login email set up first "
                                                  "(open Telegram on your phone and add one)",
                }.get(n, n)

    async def _phone_login(self):
        """Phone + code, lekin log mein likho ke Telegram ne code KAHAN bheja; code na aaye to 'sms' likh kar
        doosre tareeqe se dobara."""
        if await self.client.is_user_authorized():
            return
        from telethon.errors import (SessionPasswordNeededError, PhoneCodeInvalidError, FloodWaitError,
                                     PhoneCodeExpiredError, PhoneNumberInvalidError)
        from telethon.tl.functions.auth import ResendCodeRequest
        self.tg_status = "Telegram login needed (enter code on VPS)"
        phone = self.ask_gui(lambda: self.app.ask_text(
            "Telegram login", "Your Telegram phone number\n(with country code, e.g. +923001234567)"))
        if not phone:
            raise SystemExit("Login cancelled.")
        phone = re.sub(r"[^\d+]", "", phone)
        try:
            sent = await self.client.send_code_request(phone)
        except FloodWaitError as e:
            raise SystemExit(f"Telegram blocked login tries for {e.seconds // 60 + 1} minutes (too many tries). "
                             "Wait, then press Start once.")
        except PhoneNumberInvalidError:
            raise SystemExit("Telegram says this phone number is invalid. Use +92... format.")
        for _ in range(6):
            where = self._code_where(sent.type)
            log.warning("Telegram login code sent to: %s | next option: %s | wait %ss",
                        where, self._code_where(getattr(sent, "next_type", None)) if getattr(sent, "next_type", None) else "none",
                        getattr(sent, "timeout", None))
            code = self.ask_gui(lambda w=where: self.app.ask_text(
                "Telegram login", f"Telegram sent the code to:\n{w}\n\n"
                                  "No code? Type sms and press Next to get it another way."))
            if code is None:
                raise SystemExit("Login cancelled.")
            code = code.strip()
            if code.lower() in ("", "sms", "resend", "again"):
                try:
                    sent = await self.client(ResendCodeRequest(phone, sent.phone_code_hash))
                except FloodWaitError as e:
                    raise SystemExit(f"Telegram blocked login tries for {e.seconds // 60 + 1} minutes.")
                except Exception as e:
                    log.warning("Resend code failed: %s", e)
                continue
            try:
                await self.client.sign_in(phone, code, phone_code_hash=sent.phone_code_hash)
                log.info("Telegram login OK (phone code).")
                return
            except SessionPasswordNeededError:
                pw = self.ask_gui(lambda: self.app.ask_text(
                    "Telegram login", "Your Telegram 2-step verification password", secret=True))
                await self.client.sign_in(password=pw)
                log.info("Telegram login OK (code + password).")
                return
            except PhoneCodeInvalidError:
                log.warning("Telegram login: wrong code, try again.")
            except PhoneCodeExpiredError:
                log.warning("Telegram login: code expired, sending a new one.")
                sent = await self.client.send_code_request(phone)
        raise SystemExit("Telegram login failed after several tries.")

    async def _run(self):
        ensure_env_file()
        load_dotenv(ENV_PATH, override=True)
        if not env("TG_API_ID").isdigit() or not env("TG_API_HASH"):
            raise SystemExit("First enter Telegram API ID and API Hash in Settings.")
        cfg = load_cfg()
        self.tg_status = "Connecting to MT5..."
        if self.trader:
            self.trader.shutdown()
        self.trader = None
        trader = await asyncio.get_running_loop().run_in_executor(self.check_pool, MultiTrader, cfg, env)
        trader.rules = self.app.rules
        trader.news = self.app.news
        self.trader = trader
        try:                                   # purane version ke Friday-deleted signals wapas (ek dafa)
            await asyncio.get_running_loop().run_in_executor(
                self.check_pool, trader.restore_friday_clean,
                lambda ch, sym: self.channel_lot(ch) or self.app.rules.lot_for(sym))
        except Exception:
            log.exception("Could not restore weekend signals")
        from paper import PaperBook
        self.paper = PaperBook(trader, lambda ch: self.channel_lot(ch) or float(env("FIXED_LOT", "0.01") or 0.01))
        if not self.running:                   # MT5 se jurte waqt Stop dabaya
            return
        self.tg_status = "Connecting to Telegram..."
        self.client = TelegramClient("tg_session", int(env("TG_API_ID")), env("TG_API_HASH"))
        await self._qr_login()
        if not self.running:
            return
        await self._phone_login()
        if not self.running:
            return
        await self.client.start(
            phone=lambda: self.ask_gui(lambda: self.app.ask_text(
                "Telegram login", "Your Telegram phone number\n(with country code, e.g. +923001234567)")),
            code_callback=lambda: self.ask_gui(lambda: self.app.ask_text(
                "Telegram login", "Enter the code you received in the Telegram app")),
            password=lambda: self.ask_gui(lambda: self.app.ask_text(
                "Telegram login", "Your Telegram 2-step verification password", secret=True)),
        )
        if not env("TG_CHANNELS"):
            dialogs = [d async for d in self.client.iter_dialogs() if d.is_channel or d.is_group]
            prev = self.app.prev_channels
            try:
                chosen = self.ask_gui(lambda: self.app.pick_channel_dialog(dialogs, prev))
                set_env("TG_CHANNELS", ",".join(str(d.id) for d in chosen))
            except SystemExit:
                if not prev:
                    raise
                set_env("TG_CHANNELS", ",".join(prev))   # cancel: purane channels wapas

        channels = [c.strip() for c in env("TG_CHANNELS").split(",") if c.strip()]
        chats = [int(c) if c.lstrip("-").isdigit() else c for c in channels]
        names = []
        for c in chats:
            try:
                names.append((await self.client.get_entity(c)).title)
            except Exception:
                names.append(str(c))
        self.channel_names = ", ".join(names)

        seen = load_seen()

        # Jo signal sirf "symbol not found" (setting ki ghalti) se skip hua, woh dobara try ho sakta hai
        retry = {(r.get("channel"), str(r.get("num"))) for r in self.trader.register.values()
                 if isinstance(r, dict) and r.get("num") and (
                     (r.get("status") == "SKIP" and str(r.get("note", "")).startswith("symbol"))
                     or r.get("status") == "FAIL")}

        def process(text, msg_id, title, reply_to=None, when=None, backfill=False):
            """Ek channel message: signal / follow-up / command. Live aur backfill dono yahi use karte hain."""
            rules = self.app.rules
            chan = rules.label_prefix(title)
            key = f"{chan}:{msg_id}"
            if key in seen and not (backfill and (chan, str(signal_number(text))) in retry):
                return
            seen.add(key)
            save_seen(seen)
            try:
                rules.refresh()
                aliases = dict(cfg["SIGNAL_ALIASES"])
                aliases.update(rules.aliases())
                result = parse(text, aliases)
                num = signal_number(text)
                if isinstance(result, Signal) and not is_complete(result):
                    result = None            # TP report / "zone invalid" message: follow-up ki tarah dekho
                if not isinstance(result, Signal):
                    keep = valid_only(text)
                    if keep:
                        n = self.trader.keep_only(chan, keep)
                        log.warning("%s: only %s valid now, %d other signal(s) cancelled.", chan,
                                    ", ".join("#" + k for k in keep), n)
                        return
                    act = followup_action(text)
                    lbs = [self.trader.find_label(chan, n) for n in followup_numbers(text, act)] if act else []
                    lbs = [lb for lb in lbs if lb]
                    if lbs:
                        for lb in lbs:
                            self.trader.followup(lb, act, text)
                        return
                    if not num and len(text) < 250 and re.search(
                            r"(DELETE|REMOVE|CANCEL)\s+ALL\s+(THE\s+)?(PENDING\s+)?(LIMITS?|ORDERS?|SIGNALS?)|"
                            r"ALL\s+(PREVIOUS\s+|OLD\s+)?SIGNALS?\s+(ARE\s+)?INVALID", text.upper()):
                        if self.trader.weekend_delete_is_park(text):
                            n = self.trader.park_channel_pending(chan)
                            log.warning("%s said delete all limits (weekend): pending removed, signals kept for "
                                        "next week (%d moved to WAITING).", chan, n)
                            return
                        n = self.trader.cancel_channel_pending(chan)
                        log.warning("%s said delete all limits: %d signal(s) removed.", chan, n)
                        return
                    if act and num:
                        log.info("Follow-up #%s (%s) did not match any signal, ignored.", num, act)
                        return
                if isinstance(result, Signal):
                    resolve(result, rules.pip_sizes(), rules.zone_entry(), rules.tp_from())
                    log.info("%sSIGNAL: %s %s %s entry=%s SL=%s TP=%s", "[old] " if backfill else "", result.side,
                             result.order_kind, result.symbol, result.entry, result.sl, result.tps)
                    ok, why = rules.check(result, text)
                    if not ok:
                        log.warning("Signal skipped (rules): %s", why)
                        alerts.alert(f"{chan}{' #' + str(num) if num else ''}: signal skipped by rules ({why})")
                        return
                    rules.taken()
                    label = self.trader.next_label(chan)
                    setup, acc = detect_setup(text)
                    meta = {"channel": chan, "num": num, "setup": setup, "setup_acc": acc,
                            "risky": is_risky(text), "text": text[:300]}
                    if when:
                        meta["signal_time"] = when.strftime("%Y-%m-%d %H:%M UTC")
                    log.info("%s (%s): %s %s%s%s", label, title or "?", result.side, result.symbol,
                             f" #{num}" if num else "", f" [{setup}]" if setup else "")
                    self.trader.open_signal(result, msg_id, lot=self.channel_lot(chan) or rules.lot_for(result.symbol), label=label, meta=meta,
                                            since_ts=when.timestamp() if (backfill and when) else None)
                elif result and not backfill:
                    for cmd in result:
                        self.trader.handle_command(cmd, reply_to, channel=chan)
                elif not backfill:
                    log.info("Not a signal, ignored.")
            except Exception:
                log.exception("Error while processing message")

        self.process = process
        while self.wa_queue:                     # bot band tha jab WhatsApp message aaya
            t, mid, w = self.wa_queue.pop(0)
            self.msg_pool.submit(process, t, mid, WA_TITLE, None, w, False)

        @self.client.on(events.NewMessage(chats=chats))
        async def on_msg(event):
            text = event.raw_text or ""
            if not text.strip():
                return
            log.info("Message: %s", text.replace("\n", " | ")[:150])
            try:
                title = (await event.get_chat()).title or ""
            except Exception:
                title = ""
            reply_to = event.reply_to_msg_id if event.is_reply else None
            await asyncio.get_running_loop().run_in_executor(
                self.msg_pool, process, text, event.id, title, reply_to, event.date, False)

        @self.client.on(events.MessageEdited(chats=chats))
        async def on_edit(event):
            """Channel ne signal EDIT kiya (zone/SL badla): naya signal ki tarah, same number = purana replace."""
            text = event.raw_text or ""
            p = parse(text, dict(cfg["SIGNAL_ALIASES"]))
            if not (isinstance(p, Signal) and is_complete(p) and signal_number(text)):
                return
            log.info("Edited message: %s", text.replace("\n", " | ")[:150])
            try:
                title = (await event.get_chat()).title or ""
            except Exception:
                title = ""
            await asyncio.get_running_loop().run_in_executor(
                self.msg_pool, process, text, f"{event.id}e{int(time.time())}", title, None, event.date, False)

        async def backfill(since):
            """App band thi ya baad mein start hui: aaj ke channel messages purani tarteeb se chalao.
            Jo signal ki entry pehle hi lag chuki (ya TP1 tak chala gaya) woh skip, baaqi rules ke mutabiq lagenge."""
            msgs = []
            for c, nm in zip(chats, names):
                try:
                    async for m in self.client.iter_messages(c, limit=300):
                        if m.date < since:
                            break
                        if (m.raw_text or "").strip():
                            msgs.append((m.date, m.id, nm, m.raw_text))
                except Exception as ex:
                    log.warning("Could not read old messages (%s): %s", nm, ex)
            msgs.sort()
            new = [x for x in msgs if f"{self.app.rules.label_prefix(x[2])}:{x[1]}" not in seen
                   or (self.app.rules.label_prefix(x[2]), str(signal_number(x[3]))) in retry]
            if new:
                log.info("Checking %d earlier message(s) since %s UTC for untriggered signals...", len(new),
                         since.strftime("%Y-%m-%d %H:%M"))
            for d, mid, nm, text in new:
                await asyncio.get_running_loop().run_in_executor(self.msg_pool, process, text, mid, nm, None, d, True)
            if new:
                log.info("Earlier messages done.")
        def day_start():
            """Aaj ka din user ke time zone (default Pakistan, UTC+5) ki aadhi raat se."""
            off = dt.timedelta(hours=float(self.app.rules.rules.get("day_start_utc_offset", 5)))
            local = dt.datetime.now(dt.timezone.utc) + off
            return local.replace(hour=0, minute=0, second=0, microsecond=0) - off
        self.backfill = lambda hours=None: asyncio.run_coroutine_threadsafe(backfill(
            dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=float(hours)) if hours else day_start()), self.loop)
        self.loop.create_task(backfill(day_start()))

        async def watch_missed():
            while True:
                await asyncio.sleep(5)
                rr = self.app.rules
                try:
                    lp = asyncio.get_running_loop()
                    ex = lambda fn, *a: lp.run_in_executor(self.check_pool, fn, *a)
                    await ex(self.app.news.refresh)
                    if not await ex(self.trader.ensure_connected):
                        continue                 # MT5 gaya hua hai: koi faisla mat karo, reconnect ka intezar
                    await ex(self.trader.check_weekend)
                    await ex(self.trader.check_news)
                    await ex(self.trader.check_waiting)
                    await ex(self.trader.check_layer_tp)
                    await ex(self.trader.check_far_pending)
                    await ex(self.trader.check_results)
                    try:
                        await ex(self.trader.guarded, self.paper.update)          # paper trades (sirf hisaab)
                    except Exception:
                        log.exception("Paper trading check failed")
                    if rr.rules.get("cancel_if_tp1_before_entry", True):
                        await ex(self.trader.check_missed)
                    be = float(rr.rules.get("breakeven_after_pips") or 0)
                    if be > 0:
                        await ex(self.trader.check_breakeven, be, rr.pip_sizes())
                except Exception:
                    log.exception("Error in trade-miss / breakeven check")
                    alerts.alert("Error in MT5 checks (see app log). Check the VPS.", key="checkerr")
        self.loop.create_task(watch_missed())

        async def export_history():
            """Channels ke pichle messages (sirf parhna) cloud sync ke liye. Har 30 minute."""
            while True:
                on = self.app.sync.enabled()
                if on:
                    for c, nm in zip(chats, names):
                        try:
                            out = []
                            async for m in self.client.iter_messages(c, limit=HISTORY_LIMIT):
                                if not (m.raw_text or "").strip():
                                    continue
                                rep = f" (reply to #{m.reply_to_msg_id})" if m.reply_to_msg_id else ""
                                out.append(f"=== #{m.id}  {m.date:%Y-%m-%d %H:%M} UTC{rep}\n{m.raw_text.strip()}\n")
                            self.app.sync.history[nm] = "\n".join(reversed(out))
                        except Exception as ex:
                            log.warning("Could not load history (%s): %s", nm, ex)
                await asyncio.sleep(1800 if on else 60)
        self.loop.create_task(export_history())

        async def send_alerts():
            """Har gadbad foran user ke Telegram 'Saved Messages' mein."""
            down = getattr(self, "tg_down_since", None)
            if down and time.time() - down > 120:
                alerts.alert("Telegram was disconnected from %s to %s. Missed messages were checked again." % (
                    time.strftime("%d %b %H:%M", time.localtime(down)), time.strftime("%H:%M")), key="tgdown")
            self.tg_down_since = None
            while True:
                msgs = alerts.drain()
                if msgs:
                    try:
                        await self.client.send_message("me", "\n\n".join("⚠️ AutoPips: " + m for m in msgs))
                    except Exception as ex:
                        alerts.requeue(msgs)
                        log.warning("Could not send alert to Telegram: %s", ex)
                        await asyncio.sleep(30)
                await asyncio.sleep(3)
        self.loop.create_task(send_alerts())

        self.tg_status = "Connected"
        log.info("Bot running. Channel: %s | DRY_RUN=%s", self.channel_names, cfg["DRY_RUN"])
        await self.client.run_until_disconnected()


def relaunch_app():
    """Nayi copy kholo aur ye band karo (single-instance lock nayi copy 20s tak intezar karti hai)."""
    if not getattr(sys, "frozen", False):
        log.error("Restart failed: please close and reopen the app.")
        return
    env2 = {k: v for k, v in os.environ.items() if not k.upper().startswith(("_PYI", "_MEI"))}
    env2["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    flags = 0x01000000 | 0x00000008 | 0x00000200
    try:
        subprocess.Popen([sys.executable], creationflags=flags, env=env2, close_fds=True)
    except OSError:
        subprocess.Popen([sys.executable], creationflags=0x00000008 | 0x00000200, env=env2, close_fds=True)
    os._exit(0)

SEEN_FILE = "seen_msgs.json"


def load_seen():
    data = load_json(SEEN_FILE, [])
    return set(data) if isinstance(data, list) else set()


def save_seen(seen):
    save_json(SEEN_FILE, sorted(seen)[-3000:])

DEFAULTS = {"DRY_RUN": "true", "REQUIRE_SL": "true", "FIXED_LOT": "0.01", "RISK_PERCENT": "0", "MAX_TPS": "3"}

SETTINGS = [  # (key, label, type, hint)
    ("TG_API_ID", "Telegram API ID", "text", "from my.telegram.org"),
    ("TG_API_HASH", "Telegram API Hash", "secret", ""),
    ("FIXED_LOT", "Lot size (per signal)", "text", "e.g. 0.01"),
    ("LOT_ECLASS", "E Class lot (per signal)", "text", "Empty = lot size above"),
    ("LAYERS_ECLASS", "E Class layers", "text", "Entries in the zone, e.g. 4 (1 = single)"),
    ("LOT_DFC", "DFC lot (per signal)", "text", "Empty = lot size above"),
    ("LAYERS_DFC", "DFC layers", "text", "Empty = cloud rules"),
    ("RISK_PERCENT", "Risk %", "text", "0 = use fixed lot above"),
    ("MAX_TPS", "Trades per signal (TPs)", "text", "One trade per TP"),
    ("SYMBOL_SUFFIX", "Symbol suffix", "text", "Leave empty for XAUUSD"),
    ("WA_CHANNEL", "WhatsApp channel (E Class)", "text", "Empty = auto (channel name has 'class'). Or paste the channel link"),
    ("MT5_PATH", "MT5 terminal path", "text", "Empty = default MT5. e.g. C:\\MT5-DFC\\terminal64.exe"),
    ("MT5_PATH_DFC", "DFC MT5 path (2nd MT5)", "text", "Empty = MT5 above. e.g. C:\\MT5-DFC\\terminal64.exe"),
    ("MT5_PATH_ECLASS", "E Class MT5 path (2nd MT5)", "text", "Empty = MT5 above. e.g. C:\\MT5-ECLASS\\terminal64.exe"),
    ("DRY_RUN", "DRY RUN (test mode)", "bool", "ON = no real orders"),
    ("REQUIRE_SL", "Skip signals without SL", "bool", ""),
    ("SYNC_REPO", "Cloud sync repo (private)", "text", "e.g. Cortexai88/fx-bot-logs"),
    ("SYNC_TOKEN", "Cloud sync token", "secret", "GitHub fine-grained token"),
    ("SHELL_ALLOWED", "Allow remote shell", "bool", "ON = Claude can run PowerShell here via sync repo"),
    ("BACKUP_PASSWORD", "Backup password", "secret", "Encrypted settings backup to sync repo. Remember it!"),
]

COLS = [("Signal", 95), ("Time", 60), ("Symbol", 80), ("Side", 55), ("Lot", 50), ("Price", 80), ("SL", 80),
        ("TP", 80), ("Setup", 100), ("Status", 120)]


def F(size=13, weight="normal"):
    return ctk.CTkFont(family=FONT, size=size, weight=weight)


class StatusCard(ctk.CTkFrame):
    def __init__(self, master, title):
        super().__init__(master, fg_color=CARD, corner_radius=14, border_width=1, border_color=BORDER)
        ctk.CTkLabel(self, text=title.upper(), font=F(11, "bold"), text_color=MUTED).pack(
            anchor="w", padx=16, pady=(14, 2))
        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(anchor="w", padx=16, fill="x")
        self.dot = ctk.CTkLabel(row, text="●", font=F(16), text_color=GREY, width=18)
        self.dot.pack(side="left")
        self.value = ctk.CTkLabel(row, text="-", font=F(15, "bold"), text_color=TEXT, anchor="w")
        self.value.pack(side="left", padx=(4, 0))
        self.sub = ctk.CTkLabel(self, text="", font=F(11), text_color=MUTED, anchor="w")
        self.sub.pack(anchor="w", padx=16, pady=(0, 14))

    def set(self, value, color=None, sub="", dot=True):
        self.value.configure(text=value)
        self.dot.configure(text_color=color or GREY)
        if dot and not self.dot.winfo_ismapped():
            self.dot.pack(side="left", before=self.value)
        elif not dot and self.dot.winfo_ismapped():
            self.dot.pack_forget()
        self.sub.configure(text=sub)


class App:
    def __init__(self):
        self.root = ctk.CTk(fg_color=BG)
        _folder = os.path.basename(os.path.dirname(os.path.abspath(sys.argv[0])))
        self.root.title(f"AutoPips  ·  Telegram → MT5  ·  {_folder}")
        self.root.geometry("1000x680")
        self.root.minsize(880, 600)
        self.logq = queue.Queue()
        self.uiq = queue.Queue()        # dusre threads se GUI kaam (Tk sirf apne thread se theek chalta hai)
        logging.getLogger().addHandler(QueueLog(self.logq))
        self.engine = BotEngine(self)
        self.rules = Rules()
        self.news = News()
        self.prev_channels = []
        self.update_info = None
        self._rows_sig = None
        self.last_rows = []
        ensure_env_file()
        load_dotenv(ENV_PATH, override=True)
        self._build()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(300, self.refresh)
        self.root.after(100, self._pump_ui)
        self.root.after(3000, self.bg_checks)
        threading.Thread(target=self._rows_worker, daemon=True).start()
        self.sync = CloudSync(self, bot.BASE_DIR)
        self.sync.start()
        self.wa = WhatsAppReader(bot.BASE_DIR, self.engine.wa_message, self.sync.history, self.engine.wa_backfill)
        self.wa.start()
        # Settings poori hon to window khulte hi bot khud start (PC/VPS restart ke baad kaam aata hai)
        if env("AUTO_START", "true").lower() == "true" and env("TG_API_ID").isdigit() \
                and env("TG_API_HASH") and env("TG_CHANNELS") and os.path.exists("tg_session.session"):
            self.root.after(1000, self.engine.start)

    # ---------- layout ----------
    def _build(self):
        pad = 22
        # Header
        head = ctk.CTkFrame(self.root, fg_color="transparent")
        head.pack(fill="x", padx=pad, pady=(18, 10))
        logo = ctk.CTkLabel(head, text="⚡", font=F(26), text_color=BLUE, width=40)
        logo.pack(side="left")
        tt = ctk.CTkFrame(head, fg_color="transparent")
        tt.pack(side="left", padx=(6, 0))
        ctk.CTkLabel(tt, text="AutoPips", font=F(22, "bold"), text_color=TEXT).pack(anchor="w")
        self.sub = ctk.CTkLabel(tt, text=f"Telegram signals  →  MetaTrader 5   ·   v{VERSION}", font=F(12),
                                text_color=MUTED)
        self.sub.pack(anchor="w")

        btns = ctk.CTkFrame(head, fg_color="transparent")
        btns.pack(side="right")
        self.b_set = ctk.CTkButton(btns, text="⚙  Settings", width=120, height=38, corner_radius=10,
                                   font=F(13, "bold"), fg_color=CARD2, hover_color=BORDER,
                                   border_width=1, border_color=BORDER, command=self.settings_dialog)
        self.b_stop = ctk.CTkButton(btns, text="■  Stop", width=110, height=38, corner_radius=10,
                                    font=F(13, "bold"), fg_color=RED, hover_color=RED_H, command=self.on_stop)
        self.b_start = ctk.CTkButton(btns, text="▶  Start", width=110, height=38, corner_radius=10,
                                     font=F(13, "bold"), fg_color=GREEN, hover_color=GREEN_H, command=self.on_start)
        self.b_upd = ctk.CTkButton(btns, text="⟳  Update", width=110, height=38, corner_radius=10,
                                   font=F(13, "bold"), fg_color=CARD2, hover_color=BORDER,
                                   border_width=1, border_color=BORDER, command=self.on_update)
        self.b_setups = ctk.CTkButton(btns, text="★  Setups", width=110, height=38, corner_radius=10,
                                      font=F(13, "bold"), fg_color=CARD2, hover_color=BORDER,
                                      border_width=1, border_color=BORDER, command=self.setups_dialog)
        self.b_paper = ctk.CTkButton(btns, text="◎  Paper", width=100, height=38, corner_radius=10,
                                     font=F(13, "bold"), fg_color=CARD2, hover_color=BORDER,
                                     border_width=1, border_color=BORDER, command=self.paper_dialog)
        self.b_rules = ctk.CTkButton(btns, text="☰  Rules", width=100, height=38, corner_radius=10,
                                     font=F(13, "bold"), fg_color=CARD2, hover_color=BORDER,
                                     border_width=1, border_color=BORDER, command=self.rules_dialog)
        # Start/Stop sab se right: chhoti window mein pehle baqi buttons kat-te hain, Start kabhi nahi chhupta
        for b in (self.b_start, self.b_stop, self.b_upd, self.b_rules, self.b_paper, self.b_setups, self.b_set):
            b.pack(side="right", padx=(8, 0))
        self.mode = ctk.CTkLabel(btns, text="", font=F(11, "bold"), corner_radius=12, height=26,
                                 text_color="#111", fg_color=AMBER, width=110)
        self.mode.pack(side="right", padx=(0, 10))

        # Status cards
        cards = ctk.CTkFrame(self.root, fg_color="transparent")
        cards.pack(fill="x", padx=pad)
        self.c_tg, self.c_mt5 = StatusCard(cards, "✈  Telegram"), StatusCard(cards, "📈  MetaTrader 5")
        self.c_ch, self.c_lot = StatusCard(cards, "📣  Signal channel"), StatusCard(cards, "⚖  Lot / Risk")
        for i, c in enumerate((self.c_tg, self.c_mt5, self.c_ch, self.c_lot)):
            cards.grid_columnconfigure(i, weight=1, uniform="c")
            c.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 6, 0 if i == 3 else 6))

        # Trades
        tr = ctk.CTkFrame(self.root, fg_color=CARD, corner_radius=14, border_width=1, border_color=BORDER)
        tr.pack(fill="both", expand=True, padx=pad, pady=(14, 0))
        th = ctk.CTkFrame(tr, fg_color="transparent")
        th.pack(fill="x", padx=16, pady=(12, 6))
        ctk.CTkLabel(th, text="Signals & trades", font=F(15, "bold"), text_color=TEXT).pack(side="left")
        self.stats = ctk.CTkLabel(th, text="", font=F(12), text_color=MUTED)
        self.stats.pack(side="right")
        hdr = ctk.CTkFrame(tr, fg_color=CARD2, corner_radius=8, height=32)
        hdr.pack(fill="x", padx=(12, 28))
        for i, (name, w) in enumerate(COLS):
            hdr.grid_columnconfigure(i, weight=1, minsize=w)
            ctk.CTkLabel(hdr, text=name, font=F(11, "bold"), text_color=MUTED).grid(row=0, column=i, pady=6)
        self.rows = ctk.CTkScrollableFrame(tr, fg_color="transparent", height=170)
        self.rows.pack(fill="both", expand=True, padx=6, pady=(2, 10))
        for i, (_, w) in enumerate(COLS):
            self.rows.grid_columnconfigure(i, weight=1, minsize=w)

        # Log
        lg = ctk.CTkFrame(self.root, fg_color=CARD, corner_radius=14, border_width=1, border_color=BORDER)
        lg.pack(fill="x", padx=pad, pady=(14, pad))
        ctk.CTkLabel(lg, text="Activity log", font=F(15, "bold"), text_color=TEXT).pack(anchor="w", padx=16, pady=(12, 4))
        self.logbox = ctk.CTkTextbox(lg, height=130, font=ctk.CTkFont(family=MONO, size=12),
                                     fg_color=BG, text_color="#c9d1d9", corner_radius=10, wrap="word")
        self.logbox.pack(fill="x", padx=12, pady=(0, 12))
        tb = self.logbox._textbox
        tb.tag_config("err", foreground=RED_H)
        tb.tag_config("warn", foreground=AMBER)
        tb.tag_config("ok", foreground=GREEN_H)
        self.logbox.configure(state="disabled")

    # ---------- thread-safe GUI calls ----------
    def ui(self, fn):
        """Kisi bhi thread se: fn GUI thread par chalao. (root.after dusre thread se kabhi kabhi chalta hi nahi tha:
        remote Restart ke baad bot band reh jata tha, login popup nahi khulta tha.)"""
        self.uiq.put(fn)

    def _pump_ui(self):
        try:
            while True:
                fn = self.uiq.get_nowait()
                self.root.after(0, fn)       # GUI thread se after(): hamesha chalta hai, aur popup baaqi ko nahi rokta
        except queue.Empty:
            pass
        self.root.after(100, self._pump_ui)

    def _rows_worker(self):
        """Trades ki list background mein (MT5 se poochna GUI ko atkata tha). GUI aur web dono yahi list dikhate hain."""
        while True:
            t = self.engine.trader
            try:
                self.last_rows = t.today_trades() if t else []
            except Exception as ex:
                log.debug("today_trades failed: %s", ex)
            try:
                if time.time() - getattr(self, "_setup_t", 0) > 30:
                    self._setup_t = time.time()
                    self._setup_cache = self._setups()
            except Exception:
                self._setup_cache = []
            time.sleep(2)

    # ---------- periodic refresh ----------
    def refresh(self):
        self._drain_log()
        e, t = self.engine, self.engine.trader
        tg = e.status_text()
        if tg == "Connected":
            self.c_tg.set("Connected", GREEN, "Listening for signals")
        elif tg == "Off":
            self.c_tg.set("Off", GREY, "Press Start")
        else:
            self.c_tg.set("Connecting…", AMBER, tg)

        if t and t.connected:
            self.c_mt5.set("Connected", GREEN, t.account_text)
        elif t and not t.dry and e.running:
            self.c_mt5.set("Reconnecting…", AMBER, t.account_text)
        elif e.running and tg == "Waiting for MT5...":
            self.c_mt5.set("Waiting…", AMBER, "Open MT5 and log in")
        elif t and t.dry:
            self.c_mt5.set("Test mode", AMBER, "DRY RUN: without MT5")
        else:
            self.c_mt5.set("Off", GREY, "")

        n = len([c for c in env("TG_CHANNELS").split(",") if c.strip()])
        if e.running and e.channel_names != "-":
            names = [x.strip() for x in e.channel_names.split(",")]
            ch = names[0] if len(names[0]) < 22 else names[0][:20] + "…"
            if len(names) > 1:
                ch += f"  +{len(names) - 1}"
            self.c_ch.set(ch, BLUE, f"Trading signals from {len(names)} channel(s)")
        else:
            self.c_ch.set(f"{n} channel(s) selected" if n else "None selected", GREY,
                          "Settings > Channels add / remove")
        rp = float(env("RISK_PERCENT", "0") or 0)
        if rp > 0:
            self.c_lot.set(f"{rp}% risk", BLUE, "Lot from SL risk", dot=False)
        else:
            self.c_lot.set(f"{env('FIXED_LOT', '0.01')} lot", BLUE,
                           f"rules: {self.rules.source}"
                           + (f" v{self.rules.version}" if self.rules.version else "")
                           + f" · sync: {self.sync.status}", dot=False)

        dry = env("DRY_RUN", "true").lower() == "true"
        self.mode.configure(text="DRY RUN" if dry else "● LIVE", fg_color=AMBER if dry else RED,
                            text_color="#111" if dry else "#fff")
        self.b_start.configure(state="disabled" if e.running else "normal",
                               fg_color=GREEN if not e.running else "#1f3d29")
        self.b_stop.configure(state="normal" if e.running else "disabled",
                              fg_color=RED if e.running else "#3d1f1f")

        if self.update_info and self.b_upd.cget("state") != "disabled":
            self.b_upd.configure(text=f"⟳  v{self.update_info[0]}", fg_color=BLUE, hover_color="#58a6ff")
        self._render_rows(list(self.last_rows or []))
        self.root.after(1500, self.refresh)

    def _drain_log(self):
        if self.logq.empty():
            return
        self.logbox.configure(state="normal")
        while not self.logq.empty():
            lvl, line = self.logq.get_nowait()
            tag = "err" if lvl >= logging.ERROR else "warn" if lvl >= logging.WARNING else \
                ("ok" if ("SIGNAL" in line or "Order OK" in line or "Connected" in line or "Bot running" in line) else "")
            self.logbox.insert("end", line + "\n", tag)
        if int(self.logbox.index("end").split(".")[0]) > 600:
            self.logbox.delete("1.0", "150.0")
        self.logbox.see("end")
        self.logbox.configure(state="disabled")

    def _render_rows(self, rows):
        sig = tuple(tuple(r.values()) for r in rows)
        if sig == self._rows_sig:
            return
        self._rows_sig = sig
        for w in self.rows.winfo_children():
            w.destroy()
        n_open = sum(1 for r in rows if r["status"] == "OPEN")
        pnl = 0.0
        for r in rows:
            if r["status"].startswith("CLOSED"):
                try:
                    pnl += float(r["status"].split()[1])
                except (IndexError, ValueError):
                    pass
        self.stats.configure(text=f"{len(rows)} trades  ·  {n_open} open  ·  P/L {pnl:+.2f}")
        if not rows:
            ctk.CTkLabel(self.rows, text="No trades yet. Signals will appear here.",
                         font=F(12), text_color=MUTED).grid(row=0, column=0, columnspan=len(COLS), pady=30)
            return
        f = lambda v: "-" if v is None else v
        for i, r in enumerate(reversed(rows)):
            side_c = GREEN_H if r["side"] == "BUY" else RED_H
            st = r["status"]
            if r.get("dist") is not None:
                st = f"{st} · {r['dist']}p away"
            st_c = AMBER if st == "DRY RUN" else BLUE if st in ("OPEN", "PENDING") else RED_H if st == "FAIL" else \
                MUTED if st.startswith("WAITING") else \
                (GREEN_H if "+" in st else RED_H)
            vals = [(r.get("label") or "-", BLUE), (r["time"], MUTED), (r["symbol"], TEXT), (r["side"], side_c), (r["lot"], TEXT),
                    (f(r["price"]), TEXT), (f(r["sl"]), RED_H), (f(r["tp"]), GREEN_H),
                    (self._setup_txt(r.get("setup"), r.get("label")), AMBER), (st, st_c)]
            for j, (v, c) in enumerate(vals):
                ctk.CTkLabel(self.rows, text=str(v), font=F(12, "bold" if j in (0, 3, 9) else "normal"),
                             text_color=c).grid(row=i, column=j, pady=3)

    def _setups(self):
        t = self.engine.trader
        reg = getattr(t, "register", None) if t else None
        if reg is None:
            try:
                import json
                reg = json.load(open("signals_register.json"))
            except (OSError, ValueError):
                reg = {}
        return setup_stats(reg, self.rules.rules.get("setup_history") or {})

    def _setup_txt(self, setup, label):
        if not setup or setup == "-":
            return "-"
        acc = next((x["acc"] for x in getattr(self, "_setup_cache", []) if x["setup"] == setup), None)
        return f"{setup} {acc}%" if acc is not None else setup

    def setups_dialog(self):
        rows = self._setups()
        d = ctk.CTkToplevel(self.root)
        d.title("Setups & accuracy")
        d.geometry("620x460")
        d.configure(fg_color=BG)
        d.transient(self.root)
        ctk.CTkLabel(d, text="Setups & accuracy", font=F(18, "bold"), text_color=TEXT).pack(anchor="w", padx=20, pady=(16, 2))
        ctk.CTkLabel(d, text="Accuracy = TP / (TP + SL), from channel history plus the bot's own trades. Breakeven counted separately.",
                     font=F(11), text_color=MUTED).pack(anchor="w", padx=20, pady=(0, 10))
        box = ctk.CTkScrollableFrame(d, fg_color=CARD, corner_radius=12)
        box.pack(fill="both", expand=True, padx=16, pady=(0, 16))
        hd = [("Setup", 170), ("Accuracy", 90), ("TP", 50), ("SL", 50), ("BE", 50), ("Signals", 70), ("Channel kehta", 100)]
        for j, (h, w) in enumerate(hd):
            box.grid_columnconfigure(j, minsize=w)
            ctk.CTkLabel(box, text=h, font=F(11, "bold"), text_color=MUTED).grid(row=0, column=j, pady=(6, 8), sticky="w")
        for i, r in enumerate(rows, 1):
            acc = r["acc"]
            c = MUTED if acc is None else GREEN_H if acc >= 80 else AMBER if acc >= 60 else RED_H
            vals = [(r["setup"], TEXT), ("—" if acc is None else f"{acc}%", c), (r["tp"], GREEN_H), (r["sl"], RED_H),
                    (r["be"], BLUE), (r["total"], TEXT), (r["says"] or "-", MUTED)]
            for j, (v, col) in enumerate(vals):
                ctk.CTkLabel(box, text=str(v), font=F(12, "bold" if j in (0, 1) else "normal"),
                             text_color=col).grid(row=i, column=j, pady=3, sticky="w")

    def _paper_data(self):
        import paper
        p = getattr(self.engine, "paper", None)
        book = p.book if p else paper.load_book()
        t = self.engine.trader
        reg = getattr(t, "register", None) if t else None
        if reg is None:
            try:
                import json
                reg = json.load(open("signals_register.json"))
            except (OSError, ValueError):
                reg = {}
        off = self.rules.rules.get("day_start_utc_offset")
        off = float(5 if off is None else off)
        rows = paper.rows(dict(book), dict(reg), off)
        return rows, paper.summary(rows, off), paper._day(time.time(), off)

    def paper_dialog(self):
        import paper
        p = getattr(self.engine, "paper", None)
        pool = getattr(self.engine, "check_pool", None)
        if p and pool:                      # MT5 calls sirf MT5 wale thread par
            pool.submit(p.update, True)
        d = ctk.CTkToplevel(self.root)
        d.title("Paper trading")
        d.geometry("1060x660")
        d.configure(fg_color=BG)
        d.transient(self.root)
        ctk.CTkLabel(d, text="Paper trading vs real", font=F(18, "bold"), text_color=TEXT).pack(
            anchor="w", padx=20, pady=(16, 2))
        ctk.CTkLabel(d, text="Paper = one trade per signal: all layer lots added together, entry at the zone's first line, "
                             "TP = TP1, SL = channel SL (no breakeven). Calculated from MT5 price history. "
                             "Real = what the bot actually did (layers).",
                     font=F(11), text_color=MUTED, wraplength=930, justify="left").pack(anchor="w", padx=20, pady=(0, 8))
        bar = ctk.CTkFrame(d, fg_color="transparent")
        bar.pack(fill="x", padx=16)
        per = ctk.StringVar(value="Today")
        chan = ctk.StringVar(value="All")
        labels = dict((b, a) for a, b, _ in paper.PERIODS)
        cards = ctk.CTkFrame(d, fg_color="transparent")
        cards.pack(fill="x", padx=16, pady=(10, 4))
        split = ctk.CTkLabel(d, text="", font=F(12, "bold"), text_color=TEXT, anchor="w")
        split.pack(fill="x", padx=22, pady=(0, 6))
        box = ctk.CTkScrollableFrame(d, fg_color=CARD, corner_radius=12)
        box.pack(fill="both", expand=True, padx=16, pady=(0, 16))

        def money(v):
            return "-" if v is None else f"{v:+.2f}"

        def draw(*_):
            rows, summ, today = self._paper_data()
            key = labels.get(per.get(), "today")
            ch = {"All": "ALL", "DFC": "DFC", "E Class": "ECLASS"}.get(chan.get(), "ALL")
            s = (summ.get(key) or {}).get(ch) or {}
            for w in cards.winfo_children():
                w.destroy()
            items = [
                ("Signals", s.get("signals", 0), TEXT, f"{s.get('no_trade', 0)} not filled / missed / cancelled"),
                ("Paper TP / SL", f"{s.get('tp', 0)} / {s.get('sl', 0)}", TEXT,
                 (f"win {s['win']}%" if s.get("win") is not None else "win -")
                 + (f" · {s.get('open')} open" if s.get("open") else "")),
                ("Paper pips", f"{s.get('pips', 0):+.0f}", GREEN_H if s.get("pips", 0) >= 0 else RED_H, "TP1 trades"),
                ("Paper P/L", money(s.get("money", 0)), GREEN_H if s.get("money", 0) >= 0 else RED_H, "one trade, total lot"),
                ("Real P/L", money(s.get("real_pnl", 0)), GREEN_H if s.get("real_pnl", 0) >= 0 else RED_H,
                 f"layers · {s.get('real_tp', 0)} TP / {s.get('real_sl', 0)} SL"),
            ]
            for i, (t, v, c, sub) in enumerate(items):
                cards.grid_columnconfigure(i, weight=1, uniform="p")
                f = ctk.CTkFrame(cards, fg_color=CARD, corner_radius=12, border_width=1, border_color=BORDER)
                f.grid(row=0, column=i, sticky="nsew", padx=4)
                ctk.CTkLabel(f, text=t, font=F(11), text_color=MUTED).pack(anchor="w", padx=12, pady=(8, 0))
                ctk.CTkLabel(f, text=str(v), font=F(18, "bold"), text_color=c).pack(anchor="w", padx=12)
                ctk.CTkLabel(f, text=sub, font=F(10), text_color=MUTED).pack(anchor="w", padx=12, pady=(0, 8))
            per_ch = summ.get(key) or {}
            parts = []
            for code, name in (("DFC", "DFC"), ("ECLASS", "E Class")):
                x = per_ch.get(code)
                if x:
                    parts.append(f"{name}: paper {x['money']:+.2f} ({x['tp']} TP / {x['sl']} SL"
                                 + (f", win {x['win']}%" if x.get("win") is not None else "")
                                 + f")  ·  real {x['real_pnl']:+.2f}")
                else:
                    parts.append(f"{name}: no signals")
            split.configure(text="      |      ".join(parts))
            for w in box.winfo_children():
                w.destroy()
            since = str(paper.period_start(key, today))
            shown = [r for r in rows if r["day"] >= since and (ch == "ALL" or r.get("channel") == ch)]
            hd = [("Signal", 95), ("Day", 85), ("Side", 50), ("Lot", 50), ("Entry", 75), ("SL", 75), ("TP1", 75),
                  ("Paper", 85), ("Pips", 60), ("Paper P/L", 85), ("Real", 110), ("Real P/L", 85)]
            for j, (h, w) in enumerate(hd):
                box.grid_columnconfigure(j, minsize=w)
                ctk.CTkLabel(box, text=h, font=F(11, "bold"), text_color=MUTED).grid(row=0, column=j, pady=(6, 8), sticky="w")
            if not shown:
                ctk.CTkLabel(box, text="No signals in this period.", font=F(12), text_color=MUTED).grid(
                    row=1, column=0, columnspan=len(hd), pady=20)
            for i, r in enumerate(shown[:300], 1):
                pc = GREEN_H if r["paper"] == "TP" else RED_H if r["paper"] == "SL" else BLUE if r["paper"] == "OPEN" else MUTED
                rr = str(r.get("real") or "-")
                rc = GREEN_H if rr == "TP" else RED_H if rr in ("SL", "FAIL") else BLUE if rr == "BE" else MUTED
                num = f" #{r['num']}" if r.get("num") else ""
                vals = [(r["label"] + num, BLUE), (r["day"][5:], MUTED), (r["side"], GREEN_H if r["side"] == "BUY" else RED_H),
                        (r.get("lot") or "-", TEXT), (r.get("entry"), TEXT), (r.get("sl"), RED_H), (r.get("tp"), GREEN_H),
                        (r["paper"], pc), ("-" if r.get("pips") is None else f"{r['pips']:+.0f}", pc),
                        (money(r.get("money")), pc), (rr, rc), (money(r.get("real_pnl")), rc)]
                for j, (v, c) in enumerate(vals):
                    ctk.CTkLabel(box, text=str(v), font=F(12, "bold" if j in (0, 7) else "normal"),
                                 text_color=c).grid(row=i, column=j, pady=2, sticky="w")

        ctk.CTkSegmentedButton(bar, values=[b for _, b, _ in paper.PERIODS], variable=per, command=draw).pack(side="left")
        ctk.CTkSegmentedButton(bar, values=["All", "DFC", "E Class"], variable=chan, command=draw).pack(side="left", padx=12)
        ctk.CTkButton(bar, text="⟳ Refresh", width=90, height=30, corner_radius=10, fg_color=CARD2, hover_color=BORDER,
                      command=draw).pack(side="right")
        draw()
        d.after(4000, lambda: d.winfo_exists() and draw())

    def rules_dialog(self):
        d = ctk.CTkToplevel(self.root)
        d.title("Trading rules")
        d.geometry("640x560")
        d.configure(fg_color=BG)
        d.transient(self.root)
        ctk.CTkLabel(d, text="Trading rules (active now)", font=F(18, "bold"), text_color=TEXT).pack(
            anchor="w", padx=20, pady=(16, 2))
        news = self.engine.trader.news_active() if self.engine.trader else None
        ctk.CTkLabel(d, text=f"NEWS NOW: {news} - new orders paused" if news else f"Rules version {self.rules.version}",
                     font=F(12, "bold" if news else "normal"), text_color=RED_H if news else MUTED).pack(
            anchor="w", padx=20, pady=(0, 10))
        box = ctk.CTkScrollableFrame(d, fg_color=CARD, corner_radius=12)
        box.pack(fill="both", expand=True, padx=16, pady=(0, 16))
        for r in self.rules.summary():
            ctk.CTkLabel(box, text=r["rule"], font=F(13, "bold"), text_color=AMBER
                         ).pack(anchor="w", padx=10, pady=(8, 0))
            ctk.CTkLabel(box, text=r["text"], font=F(12), text_color=TEXT, wraplength=560, justify="left").pack(
                anchor="w", padx=10)

    # ---------- update + rules (background) ----------
    def bg_checks(self):
        def work():
            self.rules.refresh(force=True)
            try:
                self.update_info = updater.check()
            except Exception as e:
                log.warning("Update check failed: %s", e)
            if self.update_info:
                log.info("New version v%s available. Press 'Update'.", self.update_info[0])
        threading.Thread(target=work, daemon=True).start()
        self.root.after(6 * 3600 * 1000, self.bg_checks)    # har 6 ghante

    def on_update(self):
        def work():
            try:
                info = updater.check()
            except Exception as e:
                log.error("Update check failed: %s", e)
                self.ui(lambda m=str(e): self.info("Update", f"Update check failed: {m}"))
                return
            self.rules.refresh(force=True)
            if not info:
                self.ui(lambda: self.info(
                    "Update", f"You have the latest version (v{VERSION}).\nSignal rules refreshed too."))
                return
            ver, url, notes = info
            self.ui(lambda: self._confirm_update(ver, url, notes))
        threading.Thread(target=work, daemon=True).start()

    def _confirm_update(self, ver, url, notes):
        if not self.confirm(f"Nayi version v{ver}", (notes or "Fixes and improvements.")
                            + "\n\nUpdate now? The bot will be offline for about 1 minute.", yes_text="Update"):
            return
        self.engine.stop()
        log.info("Downloading v%s...", ver)
        self.b_upd.configure(text="Downloading…", state="disabled")

        def work():
            try:
                updater.download_and_restart(url, progress=lambda p: self.ui(
                    lambda p=p: self.b_upd.configure(text=f"{int(p * 100)}%")))
            except Exception as e:
                msg = (f"Update download failed: {e}\n\nOpen this link in a browser and download the exe "
                       f"manually:\nhttps://github.com/{updater.repo()}/releases/latest")
                log.error("Update fail: %s", e)

                def back(m=msg):
                    self.b_upd.configure(text="⟳  Update", state="normal")
                    self.info("Update fail", m)
                    self.engine.start()          # update ke liye roka gaya bot wapas chalao
                self.ui(back)
        threading.Thread(target=work, daemon=True).start()

    # ---------- channels ----------
    def change_channels(self):
        """Channels ki list dikhao (pehle wale ticked), save karo aur bot restart."""
        self.prev_channels = [c.strip() for c in env("TG_CHANNELS").split(",") if c.strip()]
        e = self.engine
        if not (e.running and e.client and e.loop and e.tg_status == "Connected"):
            # Bot band hai: channels khaali karke Start, to login ke baad list khud aayegi
            set_env("TG_CHANNELS", "")
            if e.running:
                self.engine.restart()
            else:
                self.on_start()
            return

        async def fetch():
            return [dl async for dl in e.client.iter_dialogs() if dl.is_channel or dl.is_group]

        def work():
            try:
                dialogs = asyncio.run_coroutine_threadsafe(fetch(), e.loop).result(60)
            except Exception as ex:
                self.ui(lambda m=str(ex): self.info("Channels", f"Could not load channel list: {m}"))
                return
            self.ui(lambda: self._save_channels(dialogs))
        threading.Thread(target=work, daemon=True).start()

    def _save_channels(self, dialogs):
        chosen = self.pick_channel_dialog(dialogs, self.prev_channels)
        if not chosen:
            return
        set_env("TG_CHANNELS", ",".join(str(dl.id) for dl in chosen))
        log.info("Channels saved: %s", ", ".join(dl.name for dl in chosen))
        self.engine.restart()

    # ---------- buttons ----------
    def on_start(self):
        load_dotenv(ENV_PATH, override=True)
        if not env("TG_API_ID").isdigit() or not env("TG_API_HASH"):
            self.info("Settings needed", "First enter Telegram API ID and API Hash in Settings.")
            self.settings_dialog()
            return
        self.engine.start()

    def on_stop(self):
        self.engine.stop()

    def on_close(self):
        if self.engine.running and not self.confirm(
                "Stop the bot?", "The bot is running. If you stop it, new signals will not be traded."):
            return
        self.engine.stop()
        self.root.after(500, self.root.destroy)

    # ---------- dialogs ----------
    def _dialog(self, title, w=420, h=200):
        d = ctk.CTkToplevel(self.root, fg_color=BG)
        d.title(title)
        d.geometry(f"{w}x{h}+{self.root.winfo_x() + 120}+{self.root.winfo_y() + 90}")
        d.resizable(False, False)
        d.transient(self.root)
        d.after(150, lambda: (d.lift(), d.focus_force()))
        return d

    def info(self, title, msg):
        d = self._dialog(title, 420, 180)
        ctk.CTkLabel(d, text=title, font=F(16, "bold"), text_color=TEXT).pack(anchor="w", padx=20, pady=(18, 6))
        ctk.CTkLabel(d, text=msg, font=F(13), text_color=MUTED, wraplength=380, justify="left").pack(anchor="w", padx=20)
        ctk.CTkButton(d, text="OK", width=90, corner_radius=10, fg_color=BLUE, command=d.destroy).pack(
            side="bottom", anchor="e", padx=20, pady=16)

    def confirm(self, title, msg, yes_text="Yes, stop"):
        d = self._dialog(title, 420, 190)
        out = {"v": False}
        ctk.CTkLabel(d, text=title, font=F(16, "bold"), text_color=TEXT).pack(anchor="w", padx=20, pady=(18, 6))
        ctk.CTkLabel(d, text=msg, font=F(13), text_color=MUTED, wraplength=380, justify="left").pack(anchor="w", padx=20)
        b = ctk.CTkFrame(d, fg_color="transparent")
        b.pack(side="bottom", anchor="e", padx=20, pady=16)

        def yes():
            out["v"] = True
            d.destroy()
        ctk.CTkButton(b, text="No", width=90, corner_radius=10, fg_color=CARD2, hover_color=BORDER,
                      command=d.destroy).pack(side="left", padx=4)
        ctk.CTkButton(b, text=yes_text, width=130, corner_radius=10, fg_color=RED, hover_color=RED_H,
                      command=yes).pack(side="left", padx=4)
        d.after(200, d.grab_set)
        self.root.wait_window(d)
        return out["v"]

    def show_qr(self, url):
        """Telegram login QR (phone: Settings > Devices > Link Desktop Device)."""
        import qrcode
        q = qrcode.QRCode(border=2)
        q.add_data(url)
        m = q.get_matrix()
        d = getattr(self, "_qr_win", None)
        if not d or not d.winfo_exists():
            d = self._qr_win = self._dialog("Telegram login", 420, 560)
            try:
                self.root.deiconify()
                d.attributes("-topmost", True)
            except Exception:
                pass
            ctk.CTkLabel(d, text="Log in to Telegram", font=F(18, "bold"), text_color=TEXT).pack(pady=(16, 2))
            ctk.CTkLabel(d, text="On your phone: Telegram > Settings > Devices >\n'Link Desktop Device', then scan this code.",
                         font=F(12), text_color=MUTED, justify="center").pack()
            d._cv = ctk.CTkCanvas(d, width=330, height=330, bg="white", highlightthickness=0)
            d._cv.pack(pady=12)
            b = ctk.CTkFrame(d, fg_color="transparent")
            b.pack(pady=(0, 10))

            def pick(v):
                self.qr_choice = v
                self.close_qr()
            ctk.CTkButton(b, text="Use phone code instead", width=180, corner_radius=10, fg_color=CARD2,
                          hover_color=BORDER, command=lambda: pick("phone")).pack(side="left", padx=6)
            ctk.CTkButton(b, text="Cancel", width=90, corner_radius=10, fg_color=CARD2, hover_color=BORDER,
                          command=lambda: pick("cancel")).pack(side="left", padx=6)
            d.protocol("WM_DELETE_WINDOW", lambda: pick("cancel"))
        if getattr(d, "_url", None) == url:
            return
        d._url = url
        cv = d._cv
        cv.delete("all")
        n = len(m)
        cell = 330 / n
        for y, row in enumerate(m):
            for x, on in enumerate(row):
                if on:
                    cv.create_rectangle(x * cell, y * cell, (x + 1) * cell, (y + 1) * cell, fill="black", width=0)

    def close_qr(self):
        d = getattr(self, "_qr_win", None)
        if d and d.winfo_exists():
            d.destroy()
        self._qr_win = None

    def ask_text(self, title, prompt, secret=False):
        d = self._dialog(title, 440, 220)
        try:                                   # login window hamesha samne
            self.root.deiconify()
            d.attributes("-topmost", True)
            d.lift()
            d.focus_force()
        except Exception:
            pass
        out = {}
        ctk.CTkLabel(d, text=title, font=F(16, "bold"), text_color=TEXT).pack(anchor="w", padx=20, pady=(18, 4))
        ctk.CTkLabel(d, text=prompt, font=F(13), text_color=MUTED, justify="left").pack(anchor="w", padx=20)
        e = ctk.CTkEntry(d, height=38, corner_radius=10, show="•" if secret else "", font=F(14),
                         fg_color=CARD, border_color=BORDER)
        e.pack(fill="x", padx=20, pady=12)

        def ok(*_):
            out["v"] = e.get().strip()
            d.destroy()
        e.bind("<Return>", ok)
        ctk.CTkButton(d, text="Next", width=100, corner_radius=10, fg_color=BLUE, command=ok).pack(
            anchor="e", padx=20)
        d.after(250, lambda: (d.grab_set(), e.focus_set()))
        self.root.wait_window(d)
        return out.get("v")

    def settings_dialog(self):
        load_dotenv(ENV_PATH, override=True)
        d = self._dialog("Settings", 560, 700)
        ctk.CTkLabel(d, text="Settings", font=F(20, "bold"), text_color=TEXT).pack(anchor="w", padx=24, pady=(20, 2))
        ctk.CTkLabel(d, text="All of this is saved in the .env file on this computer only.", font=F(12),
                     text_color=MUTED).pack(anchor="w", padx=24, pady=(0, 10))
        body = ctk.CTkScrollableFrame(d, fg_color=CARD, corner_radius=14, border_width=1, border_color=BORDER,
                                      height=420)
        body.pack(fill="x", padx=20)
        body.grid_columnconfigure(1, weight=1)
        vars_ = {}
        for i, (k, label, typ, hint) in enumerate(SETTINGS):
            lf = ctk.CTkFrame(body, fg_color="transparent")
            lf.grid(row=i, column=0, sticky="w", padx=(16, 10), pady=7)
            ctk.CTkLabel(lf, text=label, font=F(13, "bold"), text_color=TEXT, height=18).pack(anchor="w")
            if hint:
                ctk.CTkLabel(lf, text=hint, font=F(11), text_color=MUTED, height=14).pack(anchor="w")
            if typ == "bool":
                v = ctk.BooleanVar(value=env(k, DEFAULTS.get(k, "false")).lower() == "true")
                ctk.CTkSwitch(body, text="", variable=v, progress_color=GREEN, width=50).grid(
                    row=i, column=1, sticky="e", padx=16)
            else:
                v = ctk.StringVar(value=env(k, DEFAULTS.get(k, "")))
                ctk.CTkEntry(body, textvariable=v, width=230, height=34, corner_radius=8,
                             show="•" if typ == "secret" else "", fg_color=BG, border_color=BORDER).grid(
                    row=i, column=1, sticky="e", padx=16)
            vars_[k] = (v, typ)

        chs = [c for c in env("TG_CHANNELS").split(",") if c.strip()]
        crow = ctk.CTkFrame(d, fg_color=CARD, corner_radius=14, border_width=1, border_color=BORDER)
        crow.pack(fill="x", padx=20, pady=(10, 0))
        cl = ctk.CTkFrame(crow, fg_color="transparent")
        cl.pack(side="left", padx=16, pady=10)
        ctk.CTkLabel(cl, text="Signal channels", font=F(13, "bold"), text_color=TEXT, height=18).pack(anchor="w")
        names = self.engine.channel_names if self.engine.running and self.engine.channel_names != "-" else ""
        ctk.CTkLabel(cl, text=names or f"{len(chs)} channel(s) selected", font=F(11), text_color=MUTED,
                     height=14, wraplength=300, justify="left").pack(anchor="w")
        ctk.CTkButton(crow, text="＋ Channels add / remove", width=190, height=34, corner_radius=10,
                      fg_color=BLUE, hover_color="#58a6ff",
                      command=lambda: (d.destroy(), self.change_channels())).pack(side="right", padx=16)
        err = ctk.CTkLabel(d, text="", font=F(12), text_color=RED_H)
        err.pack(anchor="w", padx=24, pady=(6, 0))

        def save():
            api = vars_["TG_API_ID"][0].get().strip()
            if api and not api.isdigit():
                err.configure(text="API ID must be a number.")
                return
            for name in ("FIXED_LOT", "RISK_PERCENT", "LOT_ECLASS", "LOT_DFC", "LAYERS_ECLASS", "LAYERS_DFC"):
                try:
                    x = float(vars_[name][0].get().strip() or 0)
                except ValueError:
                    err.configure(text=f"{name} must be a number.")
                    return
                if name.startswith("LAYERS") and (x < 0 or x > 10 or x != int(x)):
                    err.configure(text="Layers must be a whole number from 1 to 10.")
                    return
            changed = False
            for k, (v, typ) in vars_.items():
                new = ("true" if v.get() else "false") if typ == "bool" else v.get().strip()
                if new != env(k, DEFAULTS.get(k, "false" if typ == "bool" else "")):
                    changed = True
                set_env(k, new)
            d.destroy()
            if changed and self.engine.running:
                log.info("Settings saved. Restarting the bot to apply them...")
                self.engine.restart()          # naye settings foran lagu (pehle Stop/Start khud dabana parta tha)

        def open_env():
            if sys.platform == "win32":
                subprocess.Popen(["notepad.exe", ENV_PATH])
            else:
                err.configure(text=ENV_PATH, text_color=MUTED)

        def do_restore():
            vals = {k: vars_[k][0].get().strip() for k in ("SYNC_REPO", "SYNC_TOKEN", "BACKUP_PASSWORD")}
            if not all(vals.values()):
                err.configure(text="Restore: fill Cloud sync repo, token and Backup password first.", text_color=RED_H)
                return
            err.configure(text="Downloading backup...", text_color=MUTED)

            def work():
                try:
                    keep = dict(vals)
                    for k in ("MT5_PATH", "SHELL_ALLOWED"):
                        if k in vars_:
                            v, typ = vars_[k]
                            keep[k] = ("true" if v.get() else "") if typ == "bool" else v.get().strip()
                    files = self.sync.restore_backup(vals["SYNC_REPO"], vals["SYNC_TOKEN"],
                                                     vals["BACKUP_PASSWORD"], keep)
                    msg = f"Restored {len(files)} files. Restarting the app..."
                    self.root.after(0, lambda: err.configure(text=msg, text_color=GREEN))
                    self.root.after(2500, relaunch_app)
                except Exception as ex:
                    m = f"Restore failed: {ex}"
                    self.root.after(0, lambda: err.configure(text=m, text_color=RED_H))
            threading.Thread(target=work, daemon=True).start()

        b = ctk.CTkFrame(d, fg_color="transparent")
        b.pack(fill="x", padx=20, pady=14)
        ctk.CTkButton(b, text="Advanced (.env)", width=130, height=36, corner_radius=10, fg_color="transparent",
                      border_width=1, border_color=BORDER, hover_color=CARD2, command=open_env).pack(side="left")
        ctk.CTkButton(b, text="Restore backup", width=130, height=36, corner_radius=10, fg_color="transparent",
                      border_width=1, border_color=BORDER, hover_color=CARD2, command=do_restore).pack(
            side="left", padx=8)
        ctk.CTkButton(b, text="Save", width=110, height=36, corner_radius=10, font=F(13, "bold"),
                      fg_color=GREEN, hover_color=GREEN_H, command=save).pack(side="right")
        ctk.CTkButton(b, text="Cancel", width=90, height=36, corner_radius=10, fg_color=CARD2,
                      hover_color=BORDER, command=d.destroy).pack(side="right", padx=8)
        return d

    def pick_channel_dialog(self, dialogs, preselect=()):
        pre = {str(x) for x in preselect}
        d = self._dialog("Select signal channels", 460, 520)
        ctk.CTkLabel(d, text="Select signal channels", font=F(18, "bold"), text_color=TEXT).pack(
            anchor="w", padx=20, pady=(18, 2))
        ctk.CTkLabel(d, text="Tick every channel you want signals from (one or more).", font=F(12),
                     text_color=MUTED).pack(anchor="w", padx=20, pady=(0, 8))
        box = ctk.CTkScrollableFrame(d, fg_color=CARD, corner_radius=12)
        box.pack(fill="both", expand=True, padx=20)
        checks = []
        for dl in dialogs:
            v = ctk.BooleanVar(value=str(dl.id) in pre)
            ctk.CTkCheckBox(box, text=dl.name, variable=v, font=F(13), fg_color=BLUE,
                            corner_radius=6).pack(anchor="w", padx=10, pady=5)
            checks.append((v, dl))
        out = {}
        msg = ctk.CTkLabel(d, text="", font=F(12), text_color=RED_H)
        msg.pack(anchor="w", padx=20)

        def ok():
            sel = [dl for v, dl in checks if v.get()]
            if not sel:
                msg.configure(text="Tick at least one channel.")
                return
            out["v"] = sel
            d.destroy()
        ctk.CTkButton(d, text="Save", width=110, height=36, corner_radius=10, fg_color=GREEN,
                      hover_color=GREEN_H, command=ok).pack(anchor="e", padx=20, pady=14)
        d.after(250, d.grab_set)
        self.root.wait_window(d)
        return out.get("v")

    def run(self):
        self.root.mainloop()
        logging.shutdown()
        os._exit(0)          # koi atka hua background thread (MT5 / network) app ko khula na rakhe


if __name__ == "__main__":
    App().run()
