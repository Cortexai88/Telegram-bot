"""Settings backup: .env + Telegram login + bot state files, PASSWORD se encrypted, private sync repo mein
(backup/app-backup.bin). Naye VPS par: repo + token + backup password daalo, "Restore backup" dabao.

Encryption sirf Python stdlib se (koi extra package nahi):
  PBKDF2-SHA256 (200k) -> enc key + mac key; HMAC-SHA256 counter-mode keystream XOR; HMAC-SHA256 tag.
Password ke baghair file bekaar hai (GitHub ya token leak ho tab bhi Telegram login safe).
"""
import glob
import hashlib
import hmac
import io
import logging
import os
import sqlite3
import tempfile
import zipfile

log = logging.getLogger("backup")

PATH = "backup/app-backup.bin"
MAGIC = b"APB1"
ITER = 200_000
# yeh kabhi backup nahi: har computer ki apni cheezein
_SKIP = {"cmd_done.txt", "shell_done.txt"}
# restore ke baad naye computer wali values hi rahein
KEEP_KEYS = ("SYNC_REPO", "SYNC_TOKEN", "BACKUP_PASSWORD", "MT5_PATH", "MT5_PATH_DFC", "MT5_PATH_ECLASS")


def _keys(password, salt):
    k = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ITER, 64)
    return k[:32], k[32:]


def _stream(key, nonce, data):
    out = bytearray(len(data))
    for i in range(0, len(data), 32):
        block = hmac.new(key, nonce + (i // 32).to_bytes(8, "big"), hashlib.sha256).digest()
        chunk = data[i:i + 32]
        out[i:i + len(chunk)] = bytes(a ^ b for a, b in zip(chunk, block))
    return bytes(out)


def encrypt(data, password):
    salt, nonce = os.urandom(16), os.urandom(16)
    ek, mk = _keys(password, salt)
    body = MAGIC + salt + nonce + _stream(ek, nonce, data)
    return body + hmac.new(mk, body, hashlib.sha256).digest()


def decrypt(blob, password):
    if len(blob) < 4 + 32 + 32 or blob[:4] != MAGIC:
        raise ValueError("not an AutoPips backup")
    body, tag = blob[:-32], blob[-32:]
    salt, nonce = body[4:20], body[20:36]
    ek, mk = _keys(password, salt)
    if not hmac.compare_digest(tag, hmac.new(mk, body, hashlib.sha256).digest()):
        raise ValueError("wrong backup password")
    return _stream(ek, nonce, body[36:])


def _files(base):
    names = [".env"] + [os.path.basename(p) for p in glob.glob(os.path.join(base, "*.session"))]
    names += [os.path.basename(p) for p in glob.glob(os.path.join(base, "*.json"))]
    return [n for n in dict.fromkeys(names) if n not in _SKIP and os.path.isfile(os.path.join(base, n))]


def _read(path):
    if path.endswith(".session"):        # Telethon ka sqlite khula ho sakta hai: safe copy
        tmp = tempfile.mktemp(suffix=".session")
        try:
            src = sqlite3.connect(path, timeout=10)
            dst = sqlite3.connect(tmp)
            with dst:
                src.backup(dst)
            src.close()
            dst.close()
            return open(tmp, "rb").read()
        except sqlite3.Error:
            return open(path, "rb").read()
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
    return open(path, "rb").read()


def snapshot(base):
    """(zip bytes, content hash). Hash sirf settings + login ka (state files har minute badalti hain)."""
    buf = io.BytesIO()
    h = hashlib.sha256()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for n in _files(base):
            data = _read(os.path.join(base, n))
            z.writestr(n, data)
            if n == ".env" or n.endswith(".session"):
                h.update(n.encode() + b"\0" + data)
    return buf.getvalue(), h.hexdigest()


PENDING = "restore_pending"


def restore(base, blob, password, keep=None):
    """Backup ki files restore_pending/ mein rakho; app agli dafa khulte hi (apply_pending) lagati hai,
    kyun ke chalti app ki tg_session Windows par badli nahi ja sakti. keep: .env keys jo is computer ki rahein."""
    data = decrypt(blob, password)
    keep = {k: v for k, v in (keep or {}).items() if v}
    stage = os.path.join(base, PENDING)
    os.makedirs(stage, exist_ok=True)
    written = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for n in z.namelist():
            if os.path.basename(n) != n or n in _SKIP or n.startswith(".."):
                continue
            body = z.read(n)
            if n == ".env":
                lines = [ln for ln in body.decode("utf-8", "replace").splitlines()
                         if ln.split("=", 1)[0].strip() not in keep]
                lines += [f"{k}={v}" for k, v in keep.items()]
                body = ("\n".join(lines) + "\n").encode("utf-8")
            with open(os.path.join(stage, n), "wb") as f:
                f.write(body)
            written.append(n)
    log.warning("Backup downloaded (%s). It is applied when the app restarts.", ", ".join(written))
    return written


def apply_pending(base):
    """App start par (Telegram / MT5 khulne se pehle): restore_pending/ ki files asal jagah. Purani -> *.bak"""
    stage = os.path.join(base, PENDING)
    if not os.path.isdir(stage):
        return []
    done = []
    for n in os.listdir(stage):
        src, dst = os.path.join(stage, n), os.path.join(base, n)
        try:
            if os.path.exists(dst):
                os.replace(dst, dst + ".bak")
            os.replace(src, dst)
            done.append(n)
        except OSError as e:
            log.error("Restore %s failed: %s", n, e)
    try:
        os.rmdir(stage)
    except OSError:
        pass
    if done:
        log.warning("Backup restored: %s", ", ".join(done))
    return done
