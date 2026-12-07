"""Remote shell: Claude (ya aap) private fx-bot-logs repo mein shell/cmd.json likhte hain, app usay
VPS par PowerShell mein chalata hai aur nateeja shell/<id>.txt mein wapas bhejta hai.

Hifazat:
  - Sirf tab chalta hai jab Settings > "Allow remote shell" ON ho (.env SHELL_ALLOWED=true). Default OFF.
  - Command sirf aapke PRIVATE sync repo se aati hai (wohi token jo cloud sync use karta hai).
  - Har command ka timeout (default 120s, max 30 min), ek waqt mein sirf ek command.
  - Har command bot.log mein likhi jati hai; output mein .env ke secrets [hidden] ho jate hain.
  - 10 minute se purani command nahi chalti; har id sirf ek dafa (shell_done.txt).

shell/cmd.json:
  {"id": "abc123", "ts": <ms>, "script": "Get-Process | Select -First 5",
   "timeout": 120, "upload": ["C:\\\\temp\\\\shot.png"]}
Nateeja: shell/<id>.txt (exit code + output), upload files: shell/<id>/<naam>.
"""
import base64
import datetime as dt
import logging
import os
import re
import subprocess
import threading
import time

log = logging.getLogger("shell")

CMD_PATH = "shell/cmd.json"
MAX_OUT = 300_000            # output ke aakhri itne characters
MAX_UPLOAD = 8 * 1024 * 1024
MAX_TIMEOUT = 1800
_SECRET_KEYS = re.compile(r"(TOKEN|HASH|PASS|SECRET|API_KEY|PHONE)", re.I)
_SECRET_TEXT = re.compile(r"(github_pat_\w+|ghp_\w+|gho_\w+|password\S*\s*[:=]\s*\S+)", re.I)
# yeh files kabhi upload nahi hongi (login / tokens)
_NO_UPLOAD = re.compile(r"(\.env|session|\.key$|\.pem$|cmd_done|shell_done)", re.I)


def allowed():
    return (os.getenv("SHELL_ALLOWED") or "false").strip().lower() in ("1", "true", "on", "yes")


def redact(text):
    text = _SECRET_TEXT.sub("[hidden]", text)
    for k, v in os.environ.items():
        v = (v or "").strip()
        if len(v) >= 6 and _SECRET_KEYS.search(k):
            text = text.replace(v, "[hidden]")
    return text


def _clean_env():
    """PyInstaller ke env vars na do, warna script se khuli FxSignalBot.exe purana _MEI folder dhoondti hai."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("_PYI", "_MEI"))}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def run_powershell(script, timeout=120, cwd=None):
    """PowerShell script chalao. Returns (exit_code, output_text, seconds)."""
    pre = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $ProgressPreference='SilentlyContinue'; "
    enc = base64.b64encode((pre + script).encode("utf-16-le")).decode()
    args = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc]
    t0 = time.time()
    kw = dict(stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=cwd, env=_clean_env())
    p = None
    if os.name == "nt":
        # NO_WINDOW; BREAKAWAY_FROM_JOB taake script se shuru hua kaam (Start-Process) app band hone par na mare
        for flags in (0x08000000 | 0x01000000, 0x08000000):
            try:
                p = subprocess.Popen(args, creationflags=flags, **kw)
                break
            except OSError:
                continue
    if p is None:
        p = subprocess.Popen(args, **kw)
    try:
        out, _ = p.communicate(timeout=timeout)
        code = p.returncode
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True,
                           creationflags=0x08000000)
        else:
            p.kill()
        out, _ = p.communicate()
        out = (out or b"") + f"\n[timeout: stopped after {timeout}s]".encode()
        code = -1
    return code, (out or b"").decode("utf-8", errors="replace"), round(time.time() - t0, 1)


class RemoteShell:
    def __init__(self, base_dir, runner=run_powershell):
        self.base = base_dir
        self.runner = runner
        self.busy = None             # chalti command ki id
        self.last = {}               # status.json ke liye
        self.outbox = []             # (path, text|bytes): sync loop GitHub par bhejta hai
        self.lock = threading.Lock()
        self.on_done = None          # sync ko foran jagao

    def _done_file(self):
        return os.path.join(self.base, "shell_done.txt")

    def handle(self, c):
        """c = shell/cmd.json ka dict. True = nayi command shuru hui."""
        cid = re.sub(r"[^A-Za-z0-9_-]", "", str(c.get("id") or ""))[:40]
        if not cid:
            return False
        done = open(self._done_file()).read().strip() if os.path.exists(self._done_file()) else ""
        if cid == done or cid == self.busy:
            return False
        if self.busy:                # pehli khatam ho, phir yeh (agli baari)
            return False
        open(self._done_file(), "w").write(cid)
        if not allowed():
            self._finish(cid, "", None, 0, "remote shell is OFF (Settings > Allow remote shell)")
            log.warning("Remote shell command %s skipped: remote shell is OFF in Settings.", cid)
            return False
        try:
            age = time.time() - float(c.get("ts", 0)) / 1000
        except (TypeError, ValueError):
            age = 1e9
        if age > 600:
            self._finish(cid, "", None, 0, "old command (over 10 minutes), skipped")
            return False
        script = str(c.get("script") or "")
        if not script.strip():
            self._finish(cid, "", None, 0, "empty script")
            return False
        try:
            timeout = max(5, min(MAX_TIMEOUT, int(c.get("timeout") or 120)))
        except (TypeError, ValueError):
            timeout = 120
        uploads = [str(u) for u in (c.get("upload") or []) if u][:10]
        first = script.strip().splitlines()[0][:150]
        log.warning("Remote shell %s: running (%d lines, timeout %ss): %s", cid, len(script.splitlines()),
                    timeout, redact(first))
        self.busy = cid
        self.last = {"id": cid, "state": "running", "started": dt.datetime.now().strftime("%H:%M:%S")}
        threading.Thread(target=self._work, args=(cid, script, timeout, uploads), daemon=True).start()
        return True

    def _work(self, cid, script, timeout, uploads):
        try:
            code, out, secs = self.runner(script, timeout, self.base)
            note = ""
        except Exception as ex:
            code, out, secs, note = None, "", 0, f"could not start PowerShell: {ex}"
        sent = []
        for path in uploads:
            name = os.path.basename(path)
            try:
                if _NO_UPLOAD.search(name):
                    sent.append(f"{path}: not allowed (secret file)")
                    continue
                size = os.path.getsize(path)
                if size > MAX_UPLOAD:
                    sent.append(f"{path}: too big ({size} bytes)")
                    continue
                with open(path, "rb") as f:
                    data = f.read()
                safe = re.sub(r"[^A-Za-z0-9._-]", "_", name)
                with self.lock:
                    self.outbox.append((f"shell/{cid}/{safe}", data))
                sent.append(f"{path}: shell/{cid}/{safe}")
            except OSError as ex:
                sent.append(f"{path}: {ex}")
        self._finish(cid, out, code, secs, note, sent)

    def _finish(self, cid, out, code, secs, note="", sent=()):
        out = redact(out or "")
        if len(out) > MAX_OUT:
            out = f"[output cut: last {MAX_OUT} characters]\n" + out[-MAX_OUT:]
        head = [f"id: {cid}", f"time: {dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
                f"exit: {code}", f"seconds: {secs}"]
        if note:
            head.append(f"note: {note}")
        for s in sent:
            head.append(f"upload: {s}")
        text = "\n".join(head) + "\n----\n" + out
        with self.lock:
            self.outbox.append((f"shell/{cid}.txt", text))
        self.last = {"id": cid, "state": "done", "exit": code, "seconds": secs, "note": note,
                     "time": dt.datetime.now().strftime("%H:%M:%S")}
        if self.busy == cid:
            self.busy = None
        log.warning("Remote shell %s: done (exit %s, %ss)%s", cid, code, secs, f" - {note}" if note else "")
        if self.on_done:
            self.on_done()

    def take_outbox(self):
        with self.lock:
            items, self.outbox = self.outbox, []
        return items
