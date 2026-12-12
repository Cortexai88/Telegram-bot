"""
WhatsApp channel reader (E Class ab WhatsApp channel par signals deta hai).

AutoPips khud ek "linked device" ban kar WhatsApp se judti hai (browser nahi, is liye bar bar logout nahi hota).
Login: dashboard par phone number -> 8 akhar ka code -> phone: WhatsApp > Linked devices > Link with phone number.
Session file: wa_session.db (exe ke folder mein). Channel ke naye messages har ~15 second check hote hain
aur wohi rasta lete hain jo Telegram ke messages (parser -> rules -> MT5).

Sirf PARHNA: koi message bheja nahi jata.
"""
import hashlib
import json
import logging
import os
import re
import threading
import time

import alerts
from storage import load_json, save_json

log = logging.getLogger("whatsapp")

DB_NAME = "wa_session.db"
STATE_FILE = "wa_state.json"
TITLE = "E Class (WhatsApp)"        # label_prefix() -> ECLASS
POLL_SECONDS = 15
HISTORY_LIMIT = 100


def _env(k, d=""):
    return (os.getenv(k) or d).strip()


def message_text(msg):
    """WhatsApp Message proto se text (caption bhi)."""
    if msg is None:
        return ""
    for get in (lambda m: m.conversation,
                lambda m: m.extendedTextMessage.text,
                lambda m: m.imageMessage.caption,
                lambda m: m.videoMessage.caption,
                lambda m: m.documentMessage.caption,
                lambda m: m.editedMessage.message.conversation,
                lambda m: m.editedMessage.message.extendedTextMessage.text,
                lambda m: m.protocolMessage.editedMessage.conversation,
                lambda m: m.protocolMessage.editedMessage.extendedTextMessage.text):
        try:
            t = get(msg)
        except Exception:
            t = ""
        if t:
            return t
    return ""


def invite_key(s):
    m = re.search(r"whatsapp\.com/channel/([A-Za-z0-9_-]+)", s or "")
    return m.group(1) if m else ""


class WhatsAppReader:
    def __init__(self, base_dir, on_message, history=None, on_backfill=None):
        """on_message(text, server_id, edited) -> app ke Telegram wale rastay se process."""
        self.base = base_dir
        self.on_message = on_message
        self.on_backfill = on_backfill
        self.history = history if history is not None else {}
        self.status = "Off"
        self.code = None            # pairing code (8 akhar)
        self.code_time = 0
        self.pair_err = ""
        self.qr = None
        self.qr_time = 0
        self.channel = ""           # channel ka naam
        self.channels_seen = []     # follow kiye hue channels (agar E Class na mile)
        self.last_msg = ""
        self.last_poll = 0
        self.client = None
        self.jid = None
        self.thread = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._logged_out = False
        self._quick = False                 # pairing ke liye foran naya connection
        self._fresh = threading.Event()     # naye connection ka pehla QR aa gaya (pairing ho sakti hai)
        st = load_json(os.path.join(base_dir, STATE_FILE), {}) or {}
        self.last_id = int(st.get("last") or 0)
        self.texts = {int(k): v for k, v in (st.get("texts") or {}).items()}
        self.first_run = not st

    # ---------- public ----------
    @staticmethod
    def enabled():
        return _env("WA_ENABLED", "true").lower() != "false"

    def start(self):
        if not self.enabled():
            log.info("WhatsApp reader off (WA_ENABLED=false).")
            return
        if self.thread and self.thread.is_alive():
            return
        self._stop.clear()
        self.thread = threading.Thread(target=self._main, name="whatsapp", daemon=True)
        self.thread.start()
        threading.Thread(target=self._poll_loop, name="whatsapp-poll", daemon=True).start()

    def stop(self):
        self._stop.set()
        self._stop_client(self.client)

    @staticmethod
    def _stop_client(c):
        if c is None:
            return
        try:
            c._stop_finalizer.detach()   # warna GC baad mein usi naam wala NAYA client band kar deta
        except Exception:
            pass
        try:
            c.stop()
        except Exception:
            pass

    def info(self):
        """status.json ke liye."""
        code = self.code if self.code and time.time() - self.code_time < 170 else None
        return {"status": self.status, "code": code, "channel": self.channel,
                "followed": self.channels_seen[:15], "last_msg": self.last_msg, "error": self.pair_err,
                "last_poll": time.strftime("%H:%M:%S", time.localtime(self.last_poll)) if self.last_poll else ""}

    def pair(self, phone):
        """Dashboard se: phone number -> pairing code."""
        self.pair_err = ""
        res = self._pair(phone)
        if str(res).startswith("failed"):
            self.pair_err = f"{time.strftime('%H:%M')} {res}"
        return res

    def _pair(self, phone):
        phone = re.sub(r"\D", "", str(phone or ""))
        if phone.startswith("00"):
            phone = phone[2:]
        if phone.startswith("03") and len(phone) == 11:      # Pakistan 03xx -> 923xx
            phone = "92" + phone[1:]
        if len(phone) < 10:
            return "failed: phone number with country code, e.g. 923001234567"
        c = self.client
        if c is None:
            return "failed: WhatsApp not started yet, try again in 30 seconds"
        try:
            if c.is_logged_in:
                return "already linked"
        except Exception:
            pass
        try:
            fresh = c.is_connected() and self.qr_time and time.time() - self.qr_time < 60
        except Exception:
            fresh = False
        if not fresh:
            # QR ka waqt khatam ho chuka (WhatsApp ~2-3 minute baad connection band kar deta hai): naya connection
            log.info("WhatsApp: new connection for the link code...")
            self._fresh.clear()
            self._quick = True
            self._stop_client(c)
            if not self._fresh.wait(60):
                return "failed: could not reach WhatsApp, try again"
            c = self.client
            time.sleep(1)
        from neonize.utils.enum import ClientType, ClientName
        try:
            code = c.PairPhone(phone, True, ClientName.WINDOWS, ClientType.CHROME)
        except Exception as e:
            return f"failed: {e}"
        self.code, self.code_time = code, time.time()
        self.status = "Enter code on phone"
        log.warning("WhatsApp link code: %s (phone: WhatsApp > Linked devices > Link a device > "
                    "Link with phone number instead)", code)
        return f"code {code}"

    def backfill(self, ids, since):
        """Purane channel messages (server id list, khaali = sab) backfill ki tarah: jo zone 'since' ke baad
        trigger / TP ho chuka woh skip, baaqi WAITING. on_backfill(text, sid, since)."""
        c, jid = self.client, self.jid
        if c is None or jid is None:
            return "failed: WhatsApp not linked"
        msgs = []
        for m in c.get_newsletter_messages(jid, 60, 0):
            sid, t = int(m.MessageServerID or 0), message_text(m.Message)
            if sid and t and (not ids or sid in ids):
                msgs.append((sid, t))
        msgs.sort()
        for sid, t in msgs:
            self.on_backfill(t, sid, since)
        return f"{len(msgs)} WhatsApp message(s) checked"

    def relink(self):
        """Purana login hata kar naya (dashboard 'Re-link')."""
        self._logged_out = True
        c = self.client
        if c is not None:
            try:
                c.logout()
            except Exception:
                pass
            self._stop_client(c)
        return "ok, new code in ~30 seconds"

    # ---------- connection ----------
    def _db_files(self):
        return [os.path.join(self.base, DB_NAME + s) for s in ("", "-wal", "-shm", "-journal")]

    def _main(self):
        try:
            from neonize.client import NewClient
            from neonize.events import ConnectedEv, LoggedOutEv, PairStatusEv, MessageEv
            from neonize.proto.waCompanionReg.WAWebProtobufsCompanionReg_pb2 import DeviceProps
        except Exception as e:
            self.status = f"Error: {e}"
            log.exception("WhatsApp library could not load")
            return
        while not self._stop.is_set():
            self._logged_out = False
            self.jid = None
            had_session = os.path.exists(os.path.join(self.base, DB_NAME))
            self.status = "Connecting..." if had_session else "Login needed"
            try:
                c = NewClient(DB_NAME, props=DeviceProps(os="AutoPips", platformType=DeviceProps.CHROME))
            except Exception as e:
                self.status = f"Error: {e}"
                log.exception("WhatsApp client error")
                self._stop.wait(60)
                continue

            def on_qr(_c, data):
                self.qr = data.decode() if isinstance(data, bytes) else str(data)
                self.qr_time = time.time()
                self._fresh.set()
                if not str(self.status).startswith("Enter code"):
                    self.status = "Login needed"

            def on_connected(_c, _ev):
                self.status = "Connected"
                self.code = None
                self.qr = None
                log.info("WhatsApp connected.")
                threading.Thread(target=self._find_channel, daemon=True).start()

            def on_logged_out(_c, ev):
                self._logged_out = True
                self.status = "Logged out"
                log.warning("WhatsApp logged out (%s).", getattr(ev, "Reason", ""))
                alerts.alert("WhatsApp got logged out. E Class WhatsApp signals are NOT being read. "
                             "Open the dashboard and link again (code).", key="walogout", every=3600)
                self._stop_client(_c)

            def on_pair(_c, ev):
                log.info("WhatsApp linked (pair status).")

            def on_message(_c, ev):
                try:
                    src = ev.Info.MessageSource.Chat
                    if src.Server != "newsletter" or not self.jid or src.User != self.jid.User:
                        return
                    sid = int(ev.Info.ServerID or 0)
                    text = message_text(ev.Message)
                    if sid and text:
                        self._handle(sid, text)
                except Exception:
                    log.exception("WhatsApp live message error")

            c.qr(on_qr)
            c.event(ConnectedEv)(on_connected)
            c.event(LoggedOutEv)(on_logged_out)
            c.event(PairStatusEv)(on_pair)
            c.event(MessageEv)(on_message)
            self.client = c
            try:
                c.connect()           # yahan rukta hai jab tak connection band na ho
            except Exception as e:
                log.warning("WhatsApp connection ended: %s", e)
            self.client = None
            if self._stop.is_set():
                break
            if self._logged_out:
                for f in self._db_files():
                    try:
                        os.remove(f)
                    except OSError:
                        pass
                self.status = "Logged out"
            elif not self._quick:
                self.status = "Reconnecting..."
            self._stop.wait(1 if self._quick else 20)
            self._quick = False
        self.status = "Off"

    def _find_channel(self):
        """WA_CHANNEL: channel link (whatsapp.com/channel/...) ya naam ka hissa. Khaali = naam mein 'class'."""
        c = self.client
        want = _env("WA_CHANNEL")
        try:
            key = invite_key(want)
            if key:
                meta = c.get_newsletter_info_with_invite(key)
                self.jid, self.channel = meta.ID, meta.ThreadMeta.Name.Text
                try:
                    if str(meta.ViewerMeta.Role).lower() in ("", "0", "guest", "none"):
                        c.follow_newsletter(meta.ID)
                except Exception:
                    pass
            else:
                subs = list(c.get_subscribed_newletters())
                self.channels_seen = [s.ThreadMeta.Name.Text for s in subs]
                pat = (want or "class").lower()
                hit = [s for s in subs if pat in (s.ThreadMeta.Name.Text or "").lower()]
                if hit:
                    self.jid, self.channel = hit[0].ID, hit[0].ThreadMeta.Name.Text
            if not self.jid:
                self.status = "Channel not found"
                log.warning("WhatsApp: E Class channel not found. Followed channels: %s",
                            ", ".join(self.channels_seen) or "none")
                return
            log.info("WhatsApp channel: %s", self.channel)
            self.status = "Connected"
            try:
                c.newsletter_subscribe_live_updates(self.jid)
            except Exception:
                pass
            self._poll()
        except Exception as e:
            log.warning("WhatsApp channel lookup failed: %s", e)

    # ---------- messages ----------
    def _poll_loop(self):
        n = 0
        while not self._stop.wait(POLL_SECONDS):
            n += 1
            c = self.client
            if c is None:
                continue
            try:
                if not c.is_logged_in:
                    continue
            except Exception:
                continue
            if not self.jid:
                if n % 8 == 0:                    # ~2 minute: channel dobara dhoondo
                    self._find_channel()
                continue
            try:
                self._poll()
                if n % 120 == 0:                  # ~30 minute: live updates dobara
                    c.newsletter_subscribe_live_updates(self.jid)
            except Exception as e:
                log.warning("WhatsApp read failed: %s", e)

    def _poll(self):
        c, jid = self.client, self.jid
        if c is None or jid is None:
            return
        msgs = list(c.get_newsletter_messages(jid, 30, 0))
        self.last_poll = time.time()
        items = []
        for m in msgs:
            sid = int(m.MessageServerID or 0)
            t = message_text(m.Message)
            if sid and t:
                items.append((sid, t))
        items.sort()
        if self.first_run:
            # Pehli dafa: purane messages trade nahi karte (sirf yaad), aage ke naye messages trade honge
            with self._lock:
                for sid, t in items:
                    self.texts[sid] = self._h(t)
                self.last_id = max([self.last_id] + [s for s, _ in items])
                self.first_run = False
                self._save()
            log.info("WhatsApp: %d earlier channel message(s) noted (not traded). New ones will be traded.", len(items))
        else:
            for sid, t in items:
                self._handle(sid, t)
        self._history(items)

    @staticmethod
    def _h(t):
        return hashlib.md5(t.strip().encode("utf-8")).hexdigest()[:10]

    def _handle(self, sid, text):
        with self._lock:
            h = self._h(text)
            old = self.texts.get(sid)
            if old == h:
                return
            if old is None and sid <= self.last_id:
                self.texts[sid] = h          # purana message jo pehle nahi dekha (list se bahar tha)
                self._save()
                return
            edited = old is not None
            self.texts[sid] = h
            self.last_id = max(self.last_id, sid)
            self._save()
        self.last_msg = time.strftime("%H:%M:%S") + " " + text.replace("\n", " ")[:80]
        log.info("WhatsApp %s: %s", "edited" if edited else "message", text.replace("\n", " | ")[:150])
        try:
            self.on_message(text, sid, edited)
        except Exception:
            log.exception("WhatsApp message processing failed")

    def _save(self):
        keep = sorted(self.texts)[-200:]
        self.texts = {k: self.texts[k] for k in keep}
        save_json(os.path.join(self.base, STATE_FILE), {"last": self.last_id, "texts": self.texts})

    def _history(self, items):
        if not items:
            return
        out = [f"=== wa#{sid}\n{t.strip()}\n" for sid, t in items[-HISTORY_LIMIT:]]
        self.history[TITLE] = "\n".join(out)
