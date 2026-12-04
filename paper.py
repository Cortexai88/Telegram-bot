"""Paper trading: har signal ka ek simple trade (sirf hisaab, MT5 mein koi order nahi).

Tareeqa (user 4 Dec 2026): sab layers ka lot jama karo (= channel ka poora lot), us lot ki EK trade
zone ki pehli (near) line par, TP = TP1, SL = channel SL. Asal MT5 price history (M1) se nateeja.
Asal (layered) trade ka nateeja register mein 'result' / 'pnl' hai, dono saath dikhte hain.
"""
import calendar
import datetime as dt
import json
import logging
import os
import time

log = logging.getLogger("paper")

PAPER_FILE = "paper_trades.json"
FINAL = ("TP", "SL", "MISSED", "CANCELLED", "EXPIRED")
NO_TRADE = ("MISSED", "CANCELLED", "EXPIRED", "WAITING")
# Ye signal paper mein nahi gine jate (dobara aya hua / ghalat signal)
IGNORE = ("DUPLICATE", "UPDATED", "SKIP")
# Channel / rule ne limit hata di: entry se pehle ho to paper order bhi cancel
CANCEL_STATUS = ("INVALID", "FRIDAY CLEAN", "CANCELLED")
EXPIRE_DAYS = 7
PAPER_V = 2          # hisaab ka tareeqa badle to purane final nateeje dobara banao


def _ts(s):
    """Register ka 'YYYY-mm-dd HH:MM' (VPS local time) -> epoch."""
    try:
        return time.mktime(time.strptime(str(s)[:16], "%Y-%m-%d %H:%M"))
    except (TypeError, ValueError):
        return None


def start_ts(r):
    """Signal kab aya: channel message ka waqt (UTC), warna register ka created."""
    st = str(r.get("signal_time") or "")
    if st.endswith("UTC"):
        try:
            return float(calendar.timegm(time.strptime(st[:16], "%Y-%m-%d %H:%M")))
        except ValueError:
            pass
    return r.get("created_ts") or _ts(r.get("created"))


def plan(r):
    """Register row -> paper trade ki entry / SL / TP (None agar signal adhoora ho)."""
    side, sl, tp = r.get("side"), r.get("sl"), r.get("tp")
    zone = r.get("zone")
    if side not in ("BUY", "SELL") or not sl or not tp:
        return None
    if zone and len(zone) == 2:
        lo, hi = sorted(float(z) for z in zone)
        entry = hi if side == "BUY" else lo          # zone ki pehli (near) line
    elif r.get("entry"):
        entry = float(r["entry"])
    else:
        return None
    return {"side": side, "entry": round(entry, 2), "sl": float(sl), "tp": float(tp)}


def simulate(p, bars, start_ts, cancel_ts=None, now=None, near=0.0):
    """Bars (time order, dicts/rows with time/high/low/close) par ek trade chalao.

    Returns dict: status (WAITING/OPEN/TP/SL/MISSED/CANCELLED/EXPIRED), entry_ts, exit_ts, exit.
    Ek hi bar mein SL aur TP dono: SL maana (ihtiyaat). Entry wali bar mein sirf SL check.
    MISSED sirf tab: price entry ke 'near' (price mein) tak aya, fill nahi hua, phir TP1 (bot ka miss rule).
    Signal ke waqt price pehle hi TP1 se aage ho to ye miss nahi, order intezar karta hai.
    """
    now = now or time.time()
    buy = p["side"] == "BUY"
    e, sl, tp = p["entry"], p["sl"], p["tp"]
    entry_ts = None
    came_near = False
    last = None
    for b in bars:
        t, hi, lo = int(b["time"]), float(b["high"]), float(b["low"])
        if t + 60 <= start_ts:
            continue
        last = b
        if entry_ts is None:
            if cancel_ts and t >= cancel_ts:
                return {"status": "CANCELLED", "exit_ts": cancel_ts}
            if t - start_ts > EXPIRE_DAYS * 86400:
                return {"status": "EXPIRED", "exit_ts": t}
            if (buy and lo <= e) or (not buy and hi >= e):
                entry_ts = t
                if (buy and lo <= sl) or (not buy and hi >= sl):
                    return {"status": "SL", "entry_ts": t, "exit_ts": t, "exit": sl}
                continue
            if came_near and ((buy and hi >= tp) or (not buy and lo <= tp)):
                return {"status": "MISSED", "exit_ts": t}
            if (buy and lo <= e + near) or (not buy and hi >= e - near):
                came_near = True
            continue
        if (buy and lo <= sl) or (not buy and hi >= sl):
            return {"status": "SL", "entry_ts": entry_ts, "exit_ts": t, "exit": sl}
        if (buy and hi >= tp) or (not buy and lo <= tp):
            return {"status": "TP", "entry_ts": entry_ts, "exit_ts": t, "exit": tp}
    if entry_ts is None:
        if cancel_ts and cancel_ts <= now:
            return {"status": "CANCELLED", "exit_ts": cancel_ts}
        return {"status": "WAITING"}
    return {"status": "OPEN", "entry_ts": entry_ts, "exit": float(last["close"]) if last is not None else None}


class PaperBook:
    """Register ke har signal ka paper trade; final nateeje paper_trades.json mein (dobara hisaab nahi)."""

    def __init__(self, trader, lot_for_channel):
        self.t = trader
        self.lot_for = lot_for_channel
        try:
            self.book = json.load(open(PAPER_FILE)) if os.path.exists(PAPER_FILE) else {}
        except ValueError:
            self.book = {}
        self._t = 0
        self._off = None

    def _server_offset(self, mt5, sym):
        """MT5 bar time = broker server time. Server aur UTC ka farq (ghanton mein, gol)."""
        if self._off is None:
            try:
                tick = mt5.symbol_info_tick(sym)
                off = int(round((tick.time - time.time()) / 3600.0)) * 3600 if tick and tick.time else 0
            except Exception:
                off = 0
            if off < 0:              # market band (weekend): purana tick, baad mein dobara dekho
                return 0
            self._off = off
        return self._off

    def update(self, force=False):
        """Har 60 second: nayi / khuli paper trades ka hisaab MT5 history se."""
        t = self.t
        from mt5_trader import mt5
        if not (mt5 and t and t.connected):
            return
        if not force and time.time() - self._t < 60:
            return
        self._t = time.time()
        changed = False
        for lb, r in list(t.register.items()):
            if not isinstance(r, dict) or not r.get("channel") or lb.startswith("TEST"):
                continue
            old = self.book.get(lb)
            if old and old.get("status") in FINAL and old.get("v") == PAPER_V:
                continue
            if str(r.get("status", "")) in IGNORE:
                if old:
                    self.book.pop(lb, None)
                    changed = True
                continue
            p = plan(r)
            start = start_ts(r)
            if not p or not start:
                continue
            st = str(r.get("status", ""))
            cancel = None
            if st in CANCEL_STATUS or st == "NEWS WASTE":
                cancel = r.get("updated_ts") or _ts(r.get("updated"))
            sym = t.broker_symbol(r.get("symbol") or "XAUUSD")
            if not sym:
                continue
            off = self._server_offset(mt5, sym)
            try:
                bars = mt5.copy_rates_range(sym, mt5.TIMEFRAME_M1,
                                            dt.datetime.fromtimestamp(start + off - 120, dt.timezone.utc),
                                            dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=off / 3600 + 1))
            except Exception as e:
                log.debug("paper %s: no price history (%s)", lb, e)
                continue
            if bars is None or len(bars) == 0:
                continue
            bars = [{"time": int(b["time"]) - off, "high": b["high"], "low": b["low"], "close": b["close"]}
                    for b in bars]
            pip = t._pip(sym)
            miss = (t._rule("miss_pips_by_channel", {}) or {}).get(r.get("channel") or "") \
                if hasattr(t, "_rule") else None
            if not miss:
                miss = t._rule("miss_near_pips", 10) if hasattr(t, "_rule") else 10
            res = simulate(p, bars, start, cancel, near=float(miss or 10) * pip)
            lot = r.get("lot_total") or self.lot_for(r.get("channel")) or 0.01
            row = {"label": lb, "channel": r.get("channel"), "num": r.get("num"), "symbol": sym,
                   "created": r.get("created"), "start_ts": start, "lot": lot, "v": PAPER_V, **p, **res}
            if res.get("exit") is not None and res.get("entry_ts"):
                diff = (res["exit"] - p["entry"]) if p["side"] == "BUY" else (p["entry"] - res["exit"])
                row["pips"] = round(diff / pip, 1)
                otype = mt5.ORDER_TYPE_BUY if p["side"] == "BUY" else mt5.ORDER_TYPE_SELL
                try:
                    row["money"] = round(mt5.order_calc_profit(otype, sym, float(lot), p["entry"], res["exit"]) or 0, 2)
                except Exception:
                    row["money"] = None
            if row != old:
                self.book[lb] = row
                changed = True
                if row["status"] in FINAL and (not old or old.get("status") != row["status"]):
                    log.info("Paper %s: %s %s @ %s -> %s%s", lb, p["side"], lot, p["entry"], row["status"],
                             f" ({row.get('pips', 0):+.0f} pips, {row.get('money') or 0:+.2f})"
                             if row.get("pips") is not None else "")
        if changed:
            try:
                from storage import save_json
                save_json(PAPER_FILE, self.book, indent=1)
            except Exception as e:
                log.debug("paper save: %s", e)


# ---------------- reports (app + web) ----------------
def _day(ts, utc_offset_h):
    return dt.datetime.utcfromtimestamp(ts + utc_offset_h * 3600).date()


# (key, naam, kitne din peeche) - aaj samet. 0 = sirf aaj, None = sab
PERIODS = (("today", "Today", 0), ("7d", "7 days", 7), ("15d", "15 days", 15), ("21d", "21 days", 21),
           ("30d", "30 days", 30), ("3m", "3 months", 90), ("6m", "6 months", 180), ("1y", "1 year", 365),
           ("all", "All", None))


def period_start(name, today):
    days = next((d for k, _, d in PERIODS if k == name), 0)
    if days is None:
        return dt.date(1970, 1, 1)
    return today - dt.timedelta(days=max(0, days - 1))


def rows(book, register, utc_offset_h=5):
    """Paper + asal (real) nateeja har signal ka, naye pehle."""
    out = []
    for lb, p in (book or {}).items():
        g = (register or {}).get(lb) or {}
        st = p.get("status")
        out.append({
            "label": lb, "channel": p.get("channel"), "num": p.get("num"), "side": p.get("side"),
            "day": str(_day(p.get("start_ts") or 0, utc_offset_h)), "created": p.get("created"),
            "entry": p.get("entry"), "sl": p.get("sl"), "tp": p.get("tp"), "lot": p.get("lot"),
            "paper": st, "pips": p.get("pips"), "money": p.get("money"),
            "real": g.get("result") or g.get("status"), "real_pnl": g.get("pnl"),
            "final": st in FINAL,
        })
    out.sort(key=lambda x: x.get("created") or "", reverse=True)
    return out


def summary(rows_, utc_offset_h=5, now=None):
    """{period: {channel|ALL: stats}} - paper vs real."""
    today = _day(now or time.time(), utc_offset_h)
    res = {}
    for key, _, _ in PERIODS:
        since = str(period_start(key, today))
        per = {}
        for r in rows_:
            if r["day"] < since:
                continue
            for ch in ("ALL", r.get("channel") or "?"):
                s = per.setdefault(ch, {"signals": 0, "trades": 0, "tp": 0, "sl": 0, "open": 0, "no_trade": 0,
                                        "pips": 0.0, "money": 0.0, "real_pnl": 0.0, "real_trades": 0,
                                        "real_tp": 0, "real_sl": 0})
                s["signals"] += 1
                st = r["paper"]
                if st == "TP":
                    s["tp"] += 1
                elif st == "SL":
                    s["sl"] += 1
                elif st == "OPEN":
                    s["open"] += 1
                else:
                    s["no_trade"] += 1
                if st in ("TP", "SL", "OPEN"):
                    s["trades"] += 1
                    s["pips"] += float(r.get("pips") or 0)
                    s["money"] += float(r.get("money") or 0)
                if r.get("real_pnl") is not None:
                    s["real_trades"] += 1
                    s["real_pnl"] += float(r["real_pnl"] or 0)
                    if r.get("real") == "TP":
                        s["real_tp"] += 1
                    elif r.get("real") == "SL":
                        s["real_sl"] += 1
        for s in per.values():
            d = s["tp"] + s["sl"]
            s["win"] = round(100 * s["tp"] / d) if d else None
            s["pips"], s["money"], s["real_pnl"] = round(s["pips"], 1), round(s["money"], 2), round(s["real_pnl"], 2)
        res[key] = per
    return res


def load_book():
    try:
        return json.load(open(PAPER_FILE))
    except (OSError, ValueError):
        return {}
