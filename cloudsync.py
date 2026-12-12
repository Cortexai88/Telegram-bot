"""Cloud sync: app ka haal (signals, trades, log) aapke PRIVATE GitHub repo mein bhejta hai,
taake Claude wahan se dekh sake. Sirf bhejta hai, wahan se koi order nahi aata.

.env mein (Settings > Cloud sync):
  SYNC_REPO=username/fx-bot-logs      (PRIVATE repo)
  SYNC_TOKEN=github_pat_...           (fine-grained token: sirf usi repo par Contents read/write)
Token sirf is computer ki .env mein rehta hai.
"""
import base64
import datetime as dt
import hashlib
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request

from net import urlopen
import remote_shell
import backup

log = logging.getLogger("sync")
INTERVAL = 20
HEARTBEAT = 120          # kuch na badle tab bhi har 2 minute status (web par "abhi zinda hai" dikhe)
LOG_LINES = 3000
# log mein galti se koi secret aa jaye to hata do
_SECRET = re.compile(r"(github_pat_\w+|ghp_\w+|password\S*\s*[:=]\s*\S+)", re.I)


class CloudSync:
    def __init__(self, app, base_dir):
        self.app = app
        self.base = base_dir
        self.hashes = {}
        self.shas = {}
        self.pushed = {}
        self.last_cmd = {}
        self.history = {}           # channel naam -> pichle messages ka text (gui bharta hai)
        self.status = "Off"
        self.last_ok = 0.0
        self._warned = False
        self.owner = None
        self._last_problem = ""
        self.kick = threading.Event()   # command ke baad foran status bhejo (20s ka intezar nahi)
        self.shell = remote_shell.RemoteShell(base_dir)
        self.shell.on_done = self.kick.set
        self.backup_hash = None
        self.qr = None                  # Telegram login QR: web dashboard par dikhane ke liye
        self.qr_sent = "x"
        self.backup_at = 0.0

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def _cfg(self):
        repo = (os.getenv("SYNC_REPO") or "").strip().strip("/")
        tok = re.sub(r"\s+", "", (os.getenv("SYNC_TOKEN") or "")).strip("'\"")
        tok = re.sub(r"^(Bearer|token)", "", tok, flags=re.I)
        repo = re.sub(r"^(https?://)?(www\.)?github\.com/", "", repo, flags=re.I)
        repo = re.sub(r"\.git$", "", repo).strip("/")
        if not repo and not tok:
            return None, None
        if not repo or not tok:
            self._problem("Cloud sync: enter both repo and token in Settings.")
            return None, None
        if "/" not in repo:                   # sirf "fx-bot-logs" likha: owner token se pata karo
            if not self.owner:
                try:
                    self.owner = self._api("GET", "https://api.github.com/user", tok).get("login")
                except Exception:
                    self.owner = None
            if not self.owner:
                self._problem("Cloud sync: enter the full repo, e.g. Cortexai88/fx-bot-logs")
                return None, None
            repo = f"{self.owner}/{repo}"
        if repo.count("/") != 1:
            self._problem(f"Cloud sync: invalid repo name ({repo}). Use: Cortexai88/fx-bot-logs")
            return None, None
        return repo, tok

    def _problem(self, msg):
        if msg != self._last_problem:
            log.warning(msg)
            self._last_problem = msg
        self.status = "Error"

    def enabled(self):
        return bool((os.getenv("SYNC_REPO") or "").strip() and (os.getenv("SYNC_TOKEN") or "").strip())

    def _loop(self):
        time.sleep(20)
        while True:
            repo, tok = self._cfg()
            if repo:
                try:
                    self.push_qr(repo, tok)
                    self.check_commands(repo, tok)
                    self.check_shell(repo, tok)
                    self.push_all(repo, tok)
                    self.push_backup(repo, tok)
                    if self.status != "ON":
                        log.info("Cloud sync ON: %s (every %s seconds)", repo, INTERVAL)
                    self.status = "ON"
                    self._last_problem = ""
                    self.last_ok = time.time()
                    self._warned = False
                except Exception as e:
                    self.status = "Error"
                    msg = str(e)
                    if "401" in msg:
                        msg = "token invalid, deleted or expired (401). Paste a new token in Settings."
                    elif "403" in msg or "404" in msg:
                        msg += " | The token needs the fx-bot-logs repo + Contents: Read and write."
                    if msg != self._last_problem:
                        log.warning("Cloud sync failed: %s", msg)
                        self._last_problem = msg
            elif self.status != "Error":
                self.status = "Off"
            self.kick.wait(INTERVAL)
            self.kick.clear()

    # ---------- GitHub contents API ----------
    def _api(self, method, url, tok, body=None):
        req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body else None,
                                     headers={"Authorization": f"Bearer {tok}",
                                              "Accept": "application/vnd.github+json",
                                              "User-Agent": "FxSignalBot"})
        with urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")

    def _put(self, repo, tok, path, text, key=None):
        """key: badlaav check karne wala text. Kuch na badle to 10 minute mein ek dafa hi bhejo."""
        raw = text if isinstance(text, bytes) else text.encode("utf-8")
        k = key if key is not None else raw
        h = hashlib.sha1(k if isinstance(k, bytes) else k.encode("utf-8")).hexdigest()
        if self.hashes.get(path) == h and time.time() - self.pushed.get(path, 0) < HEARTBEAT:
            return
        url = f"https://api.github.com/repos/{repo}/contents/{path}"
        sha = self.shas.get(path)
        if sha is None:
            try:
                sha = self._api("GET", url, tok).get("sha")
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise RuntimeError(f"GitHub {e.code} (check repo name or token)")
                sha = None
        body = {"message": f"sync {path}", "content": base64.b64encode(raw).decode()}
        if sha:
            body["sha"] = sha
        try:
            res = self._api("PUT", url, tok, body)
        except urllib.error.HTTPError as e:
            self.shas.pop(path, None)          # sha purani ho to agli baar dobara lo
            raise RuntimeError(f"GitHub {e.code} (token needs Contents: Read and write on this repo)")
        self.shas[path] = res.get("content", {}).get("sha")
        self.hashes[path] = h
        self.pushed[path] = time.time()

    # ---------- data ----------
    def _log_today(self):
        p = os.path.join(self.base, "bot.log")
        if not os.path.exists(p):
            return ""
        today = dt.date.today().isoformat()
        with open(p, encoding="utf-8", errors="replace") as f:
            lines = [ln for ln in f.read().splitlines()[-20000:] if ln.startswith(today)]
        return "\n".join(_SECRET.sub("[hidden]", ln) for ln in lines[-LOG_LINES:]) + "\n"

    def _status(self):
        a = self.app
        e, t = a.engine, a.engine.trader
        from version import VERSION
        return {
            "updated": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "updated_utc": dt.datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"),
            "version": VERSION,
            "heartbeat": HEARTBEAT,
            "dry_run": (os.getenv("DRY_RUN") or "true").lower() == "true",
            "telegram": e.status_text() if hasattr(e, "status_text") else e.tg_status,
            "channels": e.channel_names,
            "mt5": (t.account_text if t and t.connected else
                    ("not connected (reconnecting)" if t and e.running and not t.dry else "not connected")),
            "running": bool(e.running),
            "last_command": self.last_cmd,
            "rules_version": a.rules.version,
            "lot": os.getenv("FIXED_LOT"),
            "risk_percent": os.getenv("RISK_PERCENT"),
            "today": list(getattr(a, "last_rows", []) or []),
            "waiting": list(getattr(t, "waiting", []) or []) if t else [],
            "news_now": (t.news_active() if t else None),
            "news_next": a.news.upcoming() if getattr(a, "news", None) else [],
            "setups": self._setups(),
            "market_closed": (t.market_closed() if t else None),
            "algo_off": (not t.algo_ok()) if t else None,
            "alerts": list(__import__("alerts").RECENT[-10:]),
            "rules_text": a.rules.summary(),
            "paper": self._paper(),
            "shell": {"allowed": remote_shell.allowed(), "last": self.shell.last},
            "whatsapp": a.wa.info() if getattr(a, "wa", None) else None,
        }

    def _paper(self):
        """Paper trading (zone first line -> TP1, ek trade) + asal nateeja, web dashboard ke liye."""
        try:
            rows, summ, _ = self.app._paper_data()
            return {"summary": summ, "rows": rows[:400]}
        except Exception as e:
            log.debug("paper data: %s", e)
            return None

    def _setups(self):
        from setups import setup_stats
        t = self.app.engine.trader
        return setup_stats(getattr(t, "register", None) if t else _load_reg(),
                           self.app.rules.rules.get("setup_history") or {})

    def push_all(self, repo, tok):
        items = self.shell.take_outbox()
        for i, (path, data) in enumerate(items):       # remote shell ke nateeje pehle
            try:
                self._put(repo, tok, path, data)
            except Exception:
                with self.shell.lock:                   # agli baar dobara
                    self.shell.outbox[:0] = items[i:]
                raise
        t = self.app.engine.trader
        lock = getattr(t, "lock", None)
        if lock:                                  # register doosra thread badal raha ho to copy kharab na ho
            with lock:
                st = self._status()
                reg = json.dumps(t.register, indent=1, default=str, ensure_ascii=False) if t.register else None
        else:
            st = self._status()
            reg = json.dumps(t.register, indent=1, default=str, ensure_ascii=False) if t and getattr(t, "register", None) else None
        key = json.dumps({k: v for k, v in st.items() if not k.startswith("updated")}, default=str)
        self._put(repo, tok, "status.json", json.dumps(st, indent=1, default=str, ensure_ascii=False), key)
        self._put(repo, tok, f"logs/{dt.date.today().isoformat()}.log", self._log_today())
        if reg:
            self._put(repo, tok, "signals_register.json", reg)
        for name, text in list(self.history.items()):
            safe = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_") or "channel"
            self._put(repo, tok, f"history/{safe}.txt", text)

    # ---------- mobile se commands (commands.json) ----------
    def check_commands(self, repo, tok):
        """Mobile page commands.json likhta hai: {"id": "...", "cmd": "stop", "value": ...}.
        Har id sirf ek dafa chalti hai (cmd_done.txt mein yaad)."""
        url = f"https://api.github.com/repos/{repo}/contents/commands.json"
        try:
            req = urllib.request.Request(url, headers={"Authorization": f"Bearer {tok}", "User-Agent": "FxSignalBot",
                                                       "Accept": "application/vnd.github.raw"})
            with urlopen(req, timeout=20) as r:
                c = json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return
            raise
        except ValueError:
            return
        cid = str(c.get("id") or "")
        done_f = os.path.join(self.base, "cmd_done.txt")
        done = open(done_f).read().strip() if os.path.exists(done_f) else ""
        if not cid or cid == done:
            return
        open(done_f, "w").write(cid)
        try:
            age = time.time() - float(c.get("ts", 0)) / 1000
        except (TypeError, ValueError):
            age = 0
        if age > 600:                      # 10 minute se purana command: mat chalao
            self.last_cmd = {"id": cid, "cmd": c.get("cmd"), "result": "old command, skipped"}
            return
        was_running = bool(self.app.engine.running)
        try:
            res = self.run_command(str(c.get("cmd") or ""), c.get("value"))
        except Exception as ex:
            log.exception("Mobile command failed")
            res = f"failed: {ex}"
        log.info("Mobile command: %s %s -> %s", c.get("cmd"), c.get("value", ""), res)
        self.last_cmd = {"id": cid, "cmd": c.get("cmd"), "value": c.get("value"), "result": res,
                         "time": dt.datetime.now().strftime("%H:%M:%S")}
        if res not in ("already running",) and not str(res).startswith(("failed", "lot ")) \
                and (c.get("cmd") in ("start", "stop", "restart") or was_running):
            self._confirm(cid, str(c.get("cmd") or ""))
        self.kick.set()

    # ---------- Telegram login QR on the web dashboard ----------
    def set_qr(self, url, expires=None):
        """Naya QR (ya None = login khatam). Foran GitHub par (QR sirf ~30 second chalta hai)."""
        if url == (self.qr or {}).get("url") and url is not None:
            return
        self.qr = {"url": url, "expires": expires} if url else None
        self.kick.set()

    def push_qr(self, repo, tok):
        q = self.qr
        url = (q or {}).get("url")
        if url == self.qr_sent:
            return
        if url:
            import qrcode
            m = qrcode.QRCode(border=4)
            m.add_data(url)
            body = {"active": True, "expires": q.get("expires"), "updated": time.time(),
                    "matrix": ["".join("1" if c else "0" for c in row) for row in m.get_matrix()]}
        else:
            body = {"active": False, "updated": time.time()}
        self._put(repo, tok, "login_qr.json", json.dumps(body))
        self.qr_sent = url

    # ---------- encrypted settings backup ----------
    def push_backup(self, repo, tok):
        """Settings / Telegram login badle to (ya har 12 ghante) encrypted backup. BACKUP_PASSWORD na ho to nahi."""
        pw = os.getenv("BACKUP_PASSWORD") or ""
        if not pw or time.time() - self.backup_at < 600:
            return
        try:
            data, h = backup.snapshot(self.base)
        except Exception as e:
            log.warning("Backup failed: %s", e)
            self.backup_at = time.time()
            return
        if h == self.backup_hash and time.time() - self.backup_at < 12 * 3600:
            return
        self._put(repo, tok, backup.PATH, backup.encrypt(data, pw), key=os.urandom(8).hex())
        if self.backup_hash != h:
            log.info("Settings backup saved (encrypted) to %s", backup.PATH)
        self.backup_hash, self.backup_at = h, time.time()

    def restore_backup(self, repo, tok, password, keep):
        repo = re.sub(r"^(https?://)?(www\.)?github\.com/", "", repo.strip(), flags=re.I).strip("/")
        repo = re.sub(r"\.git$", "", repo)
        tok = re.sub(r"\s+", "", tok)
        req = urllib.request.Request(f"https://api.github.com/repos/{repo}/contents/{backup.PATH}",
                                     headers={"Authorization": f"Bearer {tok}", "User-Agent": "FxSignalBot",
                                              "Accept": "application/vnd.github.raw"})
        try:
            with urlopen(req, timeout=60) as r:
                blob = r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise RuntimeError("no backup found in this repo (or token has no access)")
            if e.code == 401:
                raise RuntimeError("token invalid (401)")
            raise RuntimeError(f"GitHub {e.code}")
        return backup.restore(self.base, blob, password, keep)

    def check_shell(self, repo, tok):
        """shell/cmd.json (remote PowerShell). Sirf tab dekho jab Settings mein remote shell ON ho."""
        if not remote_shell.allowed() or self.shell.busy:
            return
        url = f"https://api.github.com/repos/{repo}/contents/{remote_shell.CMD_PATH}"
        try:
            req = urllib.request.Request(url, headers={"Authorization": f"Bearer {tok}", "User-Agent": "FxSignalBot",
                                                       "Accept": "application/vnd.github.raw"})
            with urlopen(req, timeout=20) as r:
                c = json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return
            raise
        except ValueError:
            return
        if isinstance(c, dict):
            self.shell.handle(c)

    def _confirm(self, cid, cmd):
        """Start / Stop / Restart ka ASAL natija (sirf 'Starting' nahi): bot sach mein chala ya ruka, web par dikhe."""
        want = {"start": True, "restart": True, "dry_run": None, "lot": None, "stop": False}
        if cmd not in want:
            return
        e = self.app.engine

        def watch():
            t0 = time.time()
            if cmd in ("restart", "dry_run", "lot"):
                time.sleep(5)                       # pehle purana band ho
            while time.time() - t0 < 120:
                st = e.status_text() if hasattr(e, "status_text") else e.tg_status
                if want[cmd] is False and not e.running and st == "Off":
                    res = "Stopped ✓"
                    break
                if want[cmd] is not False and e.running and st == "Connected" and e.started_at >= t0 - 1:
                    res = "Running ✓"
                    break
                time.sleep(2)
            else:
                st = e.status_text() if hasattr(e, "status_text") else e.tg_status
                res = f"not confirmed after 2 min (bot {'running' if e.running else 'stopped'}, Telegram: {st})"
            if self.last_cmd.get("id") == cid:
                self.last_cmd["result"] = f"{self.last_cmd.get('result')} → {res}"
                self.last_cmd["time"] = dt.datetime.now().strftime("%H:%M:%S")
            log.info("Mobile command %s: %s", cmd, res)
            self.kick.set()
        threading.Thread(target=watch, daemon=True).start()

    def run_command(self, cmd, value):
        a = self.app
        e = a.engine
        from bot import set_env
        if cmd == "start":
            if e.running:
                return "already running"
            e.start()                        # thread-safe: seedha (GUI ka intezar nahi)
            return "Starting"
        if cmd == "stop":
            e.stop()
            return "Stopping"
        if cmd == "restart":
            e.restart()
            return "Restarting"
        if cmd == "dry_run":
            on = str(value).lower() in ("1", "true", "on", "yes")
            set_env("DRY_RUN", "true" if on else "false")
            if e.running:
                e.restart()
            return "DRY RUN ON (test)" if on else "LIVE ON (asal orders)"
        if cmd == "lot":
            try:
                lot = round(float(value), 2)
            except (TypeError, ValueError):
                return "lot is not a number"
            if not 0.01 <= lot <= 5:
                return "lot must be between 0.01 and 5"
            set_env("FIXED_LOT", str(lot))
            if e.running:
                e.restart()
            return f"Lot {lot} set"
        if cmd == "test_trade":
            t = e.trader
            if not t:
                return "bot is off"
            return t.test_trade()
        if cmd == "news_pause":
            try:
                mins = max(0, min(600, int(float(value or 60))))
            except (TypeError, ValueError):
                mins = 60
            a.news.manual_until = time.time() + mins * 60
            return f"News pause ON for {mins} minutes" if mins else "news pause OFF"
        if cmd == "cancel_waiting":
            t = e.trader
            if not t:
                return "bot is off"
            t.cancel_waiting(str(value))
            return f"{value} removed from waiting"
        if cmd == "close_label":           # ek signal ka trade / pending order band
            t = e.trader
            if not t:
                return "bot is off"
            return t.close_label(str(value))
        if cmd == "close_all":             # bot ke sab trades + pending + waiting band
            t = e.trader
            if not t:
                return "bot is off"
            return t.close_all_bot()
        if cmd == "backfill":             # pichle X ghante ke signals dobara check (jo trigger nahi huay)
            if not (e.running and getattr(e, "backfill", None)):
                return "bot is off"
            e.backfill(value or None)
            return f"checking earlier signals ({value or 'today'}{'h' if value else ''})"
        if cmd == "wa_pair":               # WhatsApp link: phone number -> 8 akhar ka code
            return self.app.wa.pair(value)
        if cmd == "wa_backfill":           # "2484,2500@144" = yeh WhatsApp messages, pichle 144 ghante se check
            ids, _, hrs = str(value or "").partition("@")
            since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=float(hrs or 120))
            return self.app.wa.backfill({int(x) for x in ids.split(",") if x.strip().isdigit()}, since)
        if cmd == "wa_relink":             # WhatsApp ka purana login hata kar naya code
            return self.app.wa.relink()
        if cmd == "rules_refresh":
            a.rules.refresh(force=True)
            return f"rules v{a.rules.version} load"
        if cmd == "update":
            import updater
            info = updater.check()
            if not info:
                return "already on the latest version"
            ver, url, _ = info
            log.warning("Web update: downloading v%s, app will restart.", ver)
            e.stop()

            def work():
                try:
                    updater.download_and_restart(url)
                except Exception as ex:
                    log.error("Web update fail: %s", ex)
                    e.start()
            threading.Thread(target=work, daemon=True).start()
            return f"Updating to v{ver}, app back in 1-2 minutes"
        return f"unknown command: {cmd}"


def _load_reg():
    try:
        return json.load(open("signals_register.json"))
    except (OSError, ValueError):
        return {}
