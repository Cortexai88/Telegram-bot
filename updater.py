"""
Auto-update: GitHub Releases par nayi FxSignalBot.exe ho to download karke khud replace + restart.
Sirf .exe (frozen) version mein replace hota hai; Python se chalane par sirf batata hai.
"""
import json
import logging
import os
import subprocess
import sys
import tempfile
import urllib.request

from net import urlopen

from version import VERSION, DEFAULT_REPO

log = logging.getLogger("update")
UA = {"User-Agent": "FxSignalBot-updater", "Accept": "application/vnd.github+json"}


def repo():
    return (os.getenv("UPDATE_REPO") or DEFAULT_REPO).strip()


def _ver(v):
    v = v.strip().lstrip("vV")
    try:
        return tuple(int(x) for x in v.split("."))
    except ValueError:
        return (0,)


def check():
    """(nayi_version, download_url, notes) ya None."""
    r = repo()
    if r.startswith("OWNER/"):
        return None
    req = urllib.request.Request(f"https://api.github.com/repos/{r}/releases/latest", headers=UA)
    with urlopen(req, timeout=20) as resp:
        data = json.load(resp)
    tag = data.get("tag_name", "")
    if _ver(tag) <= _ver(VERSION):
        return None
    for a in data.get("assets", []):
        if a.get("name", "").lower().endswith(".exe"):
            return tag.lstrip("vV"), a["browser_download_url"], (data.get("body") or "")[:500]
    return None


def _exe_dir():
    return os.path.dirname(sys.executable)


def download(url, progress=None, tries=3):
    """Nayi exe ko exe ke folder mein <exe>.new par download karo. 3 dafa try. Path wapas.
    Har fail ki wajah log mein jati hai."""
    if not getattr(sys, "frozen", False):
        raise RuntimeError("Auto-update only works in the .exe version.")
    new = sys.executable + ".new"
    part = new + ".part"
    try:                                   # folder mein likh sakte hain?
        open(part, "wb").close()
    except OSError as e:
        raise RuntimeError(f"Cannot write in the app folder ({_exe_dir()}): {e}")
    last = None
    for attempt in range(1, tries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA["User-Agent"]})
            with urlopen(req, timeout=60) as resp, open(part, "wb") as f:
                total = int(resp.headers.get("Content-Length") or 0)
                done = 0
                log.info("Download started (try %d): %.1f MB", attempt, total / 1e6 if total else 0)
                next_log = 0.25
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    if progress and total:
                        progress(done / total)
                    if total and done / total >= next_log:
                        log.info("Download %d%%", int(done / total * 100))
                        next_log += 0.25
            size = os.path.getsize(part)
            if size < 1_000_000 or (total and size != total):
                raise RuntimeError(f"incomplete download ({size} of {total or '?'} bytes)")
            os.replace(part, new)
            return new
        except Exception as e:
            last = e
            log.warning("Update download try %d failed: %s", attempt, e)
    for f in (part, new):
        try:
            os.remove(f)
        except OSError:
            pass
    raise RuntimeError(f"Download failed after {tries} tries: {last}")


def download_and_restart(url, progress=None, before_swap=None):
    """Download karo (bot chalta rehta hai), phir before_swap() (bot band), phir exe badlo aur app dobara kholo."""
    new = download(url, progress)
    if before_swap:
        try:
            before_swap()
        except Exception as e:
            log.warning("Stopping before update: %s", e)
    swap_and_restart(new)
    os._exit(0)


def report_last_update():
    """App khulte waqt: pichhle update ka natija (update.log) app log mein likho, taake fail ki wajah dikhe."""
    if not getattr(sys, "frozen", False):
        return
    ulog = os.path.join(_exe_dir(), "update.log")
    try:
        text = open(ulog, errors="replace").read().strip()
    except OSError:
        return
    lines = " | ".join(x.strip() for x in text.splitlines() if x.strip())[:600]
    if "update OK" in text:
        log.info("Update finished OK, now running v%s. (%s)", VERSION, lines)
    else:
        log.error("Last update FAILED, still on v%s. Details: %s", VERSION, lines)
    try:
        os.replace(ulog, ulog + ".last")
    except OSError:
        pass


def swap_and_restart(new, args=""):
    """Chhoti .bat: app band hone ka intezar, phir exe.new -> exe, phir app dobara kholo."""
    exe = sys.executable
    bat = os.path.join(tempfile.gettempdir(), "fxsignalbot_update.bat")
    ulog = os.path.join(os.path.dirname(exe), "update.log")
    # Note: bina console ke "timeout" kaam nahi karta, is liye wait ke liye ping.
    with open(bat, "w") as b:
        b.write(f'''@echo off
set PYINSTALLER_RESET_ENVIRONMENT=1
echo %date% %time% update started > "{ulog}"
set n=0
:retry
ping -n 3 127.0.0.1 >nul
if not exist "{new}" (
  echo new exe missing - antivirus may have removed it >> "{ulog}"
  goto run
)
move /y "{new}" "{exe}" >> "{ulog}" 2>&1
if not errorlevel 1 goto ok
set /a n+=1
echo replace try %n% failed, old exe still locked >> "{ulog}"
if %n% lss 60 goto retry
echo update FAIL: could not replace the exe >> "{ulog}"
goto run
:ok
echo update OK >> "{ulog}"
:run
start "" "{exe}" {args}
del "%~f0"
''')
    # Purani exe ke PyInstaller env vars nayi exe tak na jayen, warna woh purana (delete ho chuka)
    # temp folder dhoondti hai: "Failed to load Python DLL ... _MEIxxxx\\python311.dll".
    clean = {k: v for k, v in os.environ.items() if not k.upper().startswith(("_PYI", "_MEI"))}
    clean["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    # PyInstaller app ke band hote hi uske "job" ke saare child process bhi band ho jate hain.
    # BREAKAWAY_FROM_JOB + DETACHED: .bat app band hone ke baad bhi chalti rahe aur exe badal sake.
    flags = 0x01000000 | 0x00000008 | 0x00000200   # BREAKAWAY_FROM_JOB | DETACHED | NEW_PROCESS_GROUP
    try:
        subprocess.Popen(["cmd", "/c", bat], creationflags=flags, env=clean, close_fds=True)
    except OSError:   # job breakaway allowed na ho
        subprocess.Popen(["cmd", "/c", bat], creationflags=0x00000008 | 0x00000200, env=clean, close_fds=True)
    log.info("Update downloaded, restarting the app...")
