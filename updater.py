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


def download_and_restart(url, progress=None):
    """Nayi exe download karo, aur ek chhoti .bat se purani ko replace karke app dobara kholo."""
    if not getattr(sys, "frozen", False):
        raise RuntimeError("Auto-update only works in the .exe version.")
    exe = sys.executable
    new = exe + ".new"
    req = urllib.request.Request(url, headers={"User-Agent": UA["User-Agent"]})
    with urlopen(req, timeout=120) as resp, open(new, "wb") as f:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        log.info("Download shuru: %.1f MB", total / 1e6 if total else 0)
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
    if os.path.getsize(new) < 1_000_000:
        os.remove(new)
        raise RuntimeError("Download incomplete, please try again later.")
    swap_and_restart(new)
    os._exit(0)


def swap_and_restart(new, args=""):
    """Chhoti .bat: app band hone ka intezar, phir exe.new -> exe, phir app dobara kholo."""
    exe = sys.executable
    bat = os.path.join(tempfile.gettempdir(), "fxsignalbot_update.bat")
    ulog = os.path.join(os.path.dirname(exe), "update.log")
    # Note: bina console ke "timeout" kaam nahi karta, is liye wait ke liye ping.
    with open(bat, "w") as b:
        b.write(f'''@echo off
set PYINSTALLER_RESET_ENVIRONMENT=1
echo %date% %time% update shuru > "{ulog}"
set n=0
:retry
ping -n 3 127.0.0.1 >nul
if not exist "{new}" (
  echo new exe missing - antivirus ne hata di? >> "{ulog}"
  goto run
)
move /y "{new}" "{exe}" >> "{ulog}" 2>&1
if not errorlevel 1 goto ok
set /a n+=1
echo try %n% fail >> "{ulog}"
if %n% lss 60 goto retry
echo update FAIL >> "{ulog}"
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
