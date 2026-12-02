"""Foran alert: koi bhi gadbad (Algo off, signal skip, Telegram band, SL) user ke Telegram 'Saved Messages'
mein jati hai, aur web dashboard par bhi dikhti hai. Telegram band ho to queue mein rehti hai, wapas aate hi jati hai."""
import queue
import time

Q = queue.Queue()
RECENT = []          # web dashboard ke liye aakhri 30 alerts
_last = {}


def alert(msg, key=None, every=1800):
    """Ek hi masla har `every` second mein sirf ek dafa."""
    k = key or msg
    now = time.time()
    if now - _last.get(k, 0) < every:
        return
    _last[k] = now
    Q.put(msg)
    RECENT.append({"time": time.strftime("%Y-%m-%d %H:%M"), "msg": msg})
    del RECENT[:-30]


def drain():
    out = []
    while True:
        try:
            out.append(Q.get_nowait())
        except queue.Empty:
            return out


def requeue(msgs):
    for m in msgs:
        Q.put(m)
