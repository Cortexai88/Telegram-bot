"""MT5 par orders lagane / manage karne ka code (sirf Windows + MT5 terminal par chalta hai)."""
import dataclasses
import functools
import logging
import os
import threading
import time

from alerts import alert
from storage import load_json, save_json

log = logging.getLogger("trader")

MT5_IMPORT_ERROR = ""
try:
    import MetaTrader5 as mt5
except Exception as _e:      # Linux/Mac par sirf DRY_RUN chalega
    mt5 = None
    MT5_IMPORT_ERROR = f"{type(_e).__name__}: {_e}"

STATE_FILE = "trades_state.json"
WAIT_FILE = "waiting_signals.json"
COUNT_FILE = "signal_counters.json"
REG_FILE = "signals_register.json"       # har signal ka record (WAITING / PENDING / OPEN / CANCELLED ...)


# Sab Traders ka ek hi MetaTrader5 connection hai (python package ek waqt mein ek terminal se jurta hai).
# Do MT5 (DFC / E Class alag) hon to har kaam se pehle sahi terminal se juro; ek lock taake beech mein koi aur na badle.
_MT5_LOCK = threading.RLock()
_ACTIVE = [None]                          # abhi kis terminal (path key) se jure hain


def _fname(base, tag):
    """trades_state.json -> trades_state_ECLASS.json (doosre MT5 wale Trader ki apni files)."""
    if not tag:
        return base
    root, ext = os.path.splitext(base)
    return f"{root}_{tag}{ext}"


MAX_TRIES = 15                            # WAITING signal ko MT5 itni dafa mana kare to chhor do (alert)


class MT5NotReady(Exception):
    """MT5 terminal abhi tayyar nahi (VPS restart ke baad band, login nahi hua...). Bot ruk-ta nahi, dobara try karta hai."""


def locked(fn):
    """Ek waqt mein sirf ek kaam (naya signal, checks, web commands, GUI list): files aur MT5 orders double na hon."""
    @functools.wraps(fn)
    def wrap(self, *a, **k):
        with self.lock:
            self._activate()
            return fn(self, *a, **k)
    return wrap


class Trader:
    def __init__(self, cfg, tag="", path=None):
        self.cfg = cfg
        self.dry = cfg["DRY_RUN"]
        self.tag = tag                     # "" = main MT5; "ECLASS" = E Class ka alag MT5
        self.path = (cfg.get("MT5_PATH") if path is None else path) or ""
        self.path = self.path.strip().strip('"')
        self.f_state, self.f_wait, self.f_reg, self.f_count = (
            _fname(f, tag) for f in (STATE_FILE, WAIT_FILE, REG_FILE, COUNT_FILE))
        self.lock = _MT5_LOCK
        self.state = load_json(self.f_state, {})
        self.session_log = []      # is session ke trades (DRY RUN mein bhi), GUI ke liye
        self.waiting = load_json(self.f_wait, [])
        self.register = load_json(self.f_reg, {})
        self.counters = load_json(self.f_count, {})
        for name in ("state", "register", "counters"):
            if not isinstance(getattr(self, name), dict):
                setattr(self, name, {})
        if not isinstance(self.waiting, list):
            self.waiting = []
        self.rules = None          # GUI rules object (pip size, 150 pips wala rule)
        self.connected = False
        self.login = None
        self._sym_cache = {}
        self.account_text = "DRY RUN (no MT5)"
        if mt5 is None:
            if not self.dry:
                raise SystemExit("MetaTrader5 package failed to load ("
                                 + (MT5_IMPORT_ERROR or "not found") + "). Please send a screenshot of this error.")
            return
        with self.lock:
            if _ACTIVE[0] is not None and _ACTIVE[0] != self.path:
                try:
                    mt5.shutdown()
                except Exception:
                    pass
                _ACTIVE[0] = None
            self._connect()

    def _activate(self):
        """Do MT5 hon to: is Trader ke terminal se juro (doosre se jure the to switch)."""
        if self.dry or mt5 is None or _ACTIVE[0] == self.path:
            return
        try:
            mt5.shutdown()
        except Exception:
            pass
        _ACTIVE[0] = None
        try:
            self._connect(switch=True)
        except MT5NotReady as e:
            if time.time() - getattr(self, "_act_warn", 0) > 120:      # 5 second wale loop mein log na bhare
                self._act_warn = time.time()
                log.warning("%s%s", f"[{self.tag} MT5] " if self.tag else "", e)

    def _connect(self, switch=False):
        """MT5 se juro. Na jure to MT5NotReady (bot band nahi hota, thori dair baad dobara try)."""
        cfg = self.cfg
        kw = {}
        if self.path:
            kw["path"] = self.path
            # Copy kiya hua MT5 folder portable chalta hai (data usi folder mein); band ho to bot khud khol deta hai.
            kw["portable"] = True
        if cfg.get("MT5_LOGIN") and not self.tag:
            kw.update(login=int(cfg["MT5_LOGIN"]), password=cfg["MT5_PASSWORD"], server=cfg["MT5_SERVER"])
        if not mt5.initialize(**kw):
            self.connected = False
            _ACTIVE[0] = None
            raise MT5NotReady(f"Could not connect to MT5: {mt5.last_error()}. Is the MT5 terminal open and logged in?")
        info = mt5.account_info()
        if info is None:
            self.connected = False
            raise MT5NotReady("MT5 is open but no trading account is logged in.")
        _ACTIVE[0] = self.path
        demo = info.trade_mode == mt5.ACCOUNT_TRADE_MODE_DEMO
        self.account_text = f"{info.login} ({'DEMO' if demo else 'REAL'}) {info.balance:.2f} {info.currency}"
        if switch and self.connected and self.login == info.login:
            return                                # do MT5 ke beech switch: sab wahi, log mat bharo
        self.connected = True
        self._sym_cache = {}
        if self.login is not None and self.login != info.login:
            log.warning("MT5 account changed: %s -> %s.", self.login, info.login)
        self.login = info.login
        log.info("MT5 connected%s: account %s, balance %s %s, server %s",
                 f" ({self.tag} MT5)" if self.tag else "", info.login, info.balance, info.currency, info.server)
        if info.trade_mode != mt5.ACCOUNT_TRADE_MODE_DEMO:
            log.warning("!!! THIS IS A REAL ACCOUNT. Test on demo first. !!!")
        self._fix_waiting_symbols()

    @locked
    def ensure_connected(self):
        """Har 5 second: MT5 terminal / account zinda hai? Nahi to dobara juro. True = sab theek."""
        if self.dry or mt5 is None:
            return True
        try:
            ok = mt5.terminal_info() is not None and mt5.account_info() is not None
        except Exception:
            ok = False
        if ok:
            if not self.connected:
                self.connected = True
            info = mt5.account_info()
            if info is not None and self.login is not None and info.login != self.login:
                self._connect()                   # terminal mein account badal diya gaya
            elif info is not None:
                demo = info.trade_mode == mt5.ACCOUNT_TRADE_MODE_DEMO
                self.account_text = f"{info.login} ({'DEMO' if demo else 'REAL'}) {info.balance:.2f} {info.currency}"
            return True
        if self.connected:
            log.error("MT5 connection lost. Reconnecting...")
            alert("MT5 connection lost on the VPS. AutoPips is reconnecting.", key="mt5down", every=1800)
        self.connected = False
        self.account_text = "MT5 reconnecting..."
        if time.time() - getattr(self, "_reconnect_t", 0) < 30:
            return False
        self._reconnect_t = time.time()
        try:
            mt5.shutdown()
        except Exception:
            pass
        try:
            self._connect()
            log.info("MT5 reconnected.")
            return True
        except MT5NotReady as e:
            log.warning("%s Retrying in 30 seconds.", e)
            return False

    def _fix_waiting_symbols(self):
        """Account badla (demo / cent / standard): saved WAITING signals ka symbol is account ka bana do."""
        changed = 0
        for w in self.waiting:
            bs = self.broker_symbol(w.get("symbol") or (w.get("sig") or {}).get("symbol") or "XAUUSD")
            if bs and bs != w.get("symbol"):
                w["symbol"] = bs
                changed += 1
        if changed:
            self._save_waiting()
            log.info("%d waiting signal(s) switched to this account's symbol.", changed)

    # ---------------- helpers ----------------
    def _save(self):
        save_json(self.f_state, self.state, indent=2)

    def _rule(self, key, default):
        r = self.rules.rules if self.rules else {}
        v = r.get(key, default)
        return default if v is None else v

    def _pip(self, symbol):
        from signal_parser import pip_size
        base = symbol[: -len(self.cfg["SYMBOL_SUFFIX"])] if self.cfg.get("SYMBOL_SUFFIX") and \
            symbol.endswith(self.cfg["SYMBOL_SUFFIX"]) else symbol
        return pip_size(base, self.rules.pip_sizes() if self.rules else None)

    @locked
    def next_label(self, prefix):
        """DFC-001, DFC-002, ECLASS-001 ..."""
        n = int(self.counters.get(prefix, 0)) + 1
        self.counters[prefix] = n
        save_json(self.f_count, self.counters)
        return f"{prefix}-{n:03d}"

    def _save_waiting(self):
        save_json(self.f_wait, self.waiting, indent=2)

    def broker_symbol(self, sym):
        cache = self.__dict__.setdefault("_sym_cache", {})
        if sym in cache and mt5 and mt5.symbol_info(cache[sym]) is not None:
            return cache[sym]
        found = self._find_symbol(sym)
        if found:
            cache[sym] = found
        return found

    def _find_symbol(self, sym):
        import re as _re
        mm = _re.match(r"^([A-Za-z]{6})(.{1,4})$", str(sym))
        if mm:                                    # purane account ka suffix hatao (XAUUSDc / XAUUSD.pro -> XAUUSD)
            sym = mm.group(1).upper()
        base = self.cfg["SYMBOL_MAP"].get(sym, sym)
        suf = self.cfg["SYMBOL_SUFFIX"]
        if suf.upper() == base.upper():          # Settings mein suffix ki jagah poora symbol likh diya
            suf = ""
        if not mt5:
            return base + suf
        cands = []
        for c in (base + suf, base, base + "m", base + "c", base + ".", base + "+", base + ".a"):
            if c not in cands:
                cands.append(c)
        try:                                       # koi bhi aur suffix: broker ki list mein dhoondo (XAUUSD.pro, XAUUSDr...)
            more = sorted((x.name for x in (mt5.symbols_get(f"*{base}*") or [])
                           if x.name.upper().startswith(base.upper())), key=len)
        except Exception:
            more = []
        cands += [c for c in more if c not in cands]
        for c in cands:
            if mt5.symbol_select(c, True):
                if c != base + suf and not getattr(self, "_sym_warned", False):
                    log.info("This account uses symbol %s (instead of %s).", c, base + suf)
                    self._sym_warned = True
                return c
        if time.time() - getattr(self, "_sym_err_t", 0) > 600:      # log spam nahi, 10 min mein ek dafa
            self._sym_err_t = time.time()
            log.error("Symbol %s not found at broker (tried: %s). Check SYMBOL_SUFFIX / SYMBOL_MAP.",
                      base, ", ".join(cands))
        return None

    def _lot(self, sym, side, entry, sl):
        if self.cfg["RISK_PERCENT"] <= 0 or sl is None or mt5 is None:
            return self.cfg["FIXED_LOT"]
        info = mt5.symbol_info(sym)
        bal = mt5.account_info().balance
        risk_money = bal * self.cfg["RISK_PERCENT"] / 100
        otype = mt5.ORDER_TYPE_BUY if side == "BUY" else mt5.ORDER_TYPE_SELL
        loss_1lot = abs(mt5.order_calc_profit(otype, sym, 1.0, entry, sl) or 0)
        if loss_1lot <= 0:
            return self.cfg["FIXED_LOT"]
        lot = risk_money / loss_1lot
        step = info.volume_step
        lot = max(info.volume_min, min(info.volume_max, int(lot / step) * step))
        return round(lot, 2)

    def _split(self, sym, total, n):
        if n <= 1:
            return [total]
        step = mt5.symbol_info(sym).volume_step if mt5 else 0.01
        minv = mt5.symbol_info(sym).volume_min if mt5 else 0.01
        units = int(round(total / step))            # poora lot step mein (0.1 = 10 x 0.01)
        if units < n or step * (units // n) < minv - 1e-9:   # lot itna chhota ke split nahi ho sakta
            return [total]
        base, extra = divmod(units, n)              # baqi pehli layers mein: 0.1 / 4 = 0.03+0.03+0.02+0.02
        return [round((base + (1 if i < extra else 0)) * step, 2) for i in range(n)]

    def _send(self, req):
        if self.dry:
            if "volume" in req:
                log.info("[DRY RUN] %s %s %s @ %s  SL %s  TP %s", req.get("type"), req["volume"],
                         req["symbol"], req.get("price"), req.get("sl", "-"), req.get("tp", "-"))
            else:
                log.info("[DRY RUN] %s", req)
            return int(time.time() * 1000) % 10**9
        if req.get("action") in (mt5.TRADE_ACTION_DEAL, mt5.TRADE_ACTION_PENDING) and not self.algo_ok():
            self.last_fail = "Algo Trading OFF"
            return None
        res = mt5.order_send(req)
        self.last_fail = None if res is not None and res.retcode in (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_PLACED) \
            else (getattr(res, "comment", "") or str(mt5.last_error()))
        if res is None or res.retcode not in (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_PLACED):
            log.error("Order fail: %s | %s", res, mt5.last_error())
            return None
        log.info("Order OK ticket=%s %s", res.order, req.get("comment"))
        return res.order

    def _live_lists(self):
        """(positions, orders) is bot ke magic wale. MT5 error par (None, None): koi faisla mat karo."""
        try:
            poss, ords = mt5.positions_get(), mt5.orders_get()
        except Exception:
            return None, None
        if poss is None or ords is None:
            return None, None
        return list(poss), list(ords)

    def algo_ok(self):
        """MT5 ka 'Algo Trading' button ON hai? OFF ho to koi order nahi lagta (10027)."""
        if self.dry or not (mt5 and self.connected):
            return True
        try:
            ok = bool(mt5.terminal_info().trade_allowed)
        except Exception:
            return True
        if not ok:
            alert("MT5 Algo Trading is OFF. No orders can be placed. Turn ON the Algo Trading button in MT5 now.",
                  key="algo", every=900)
        if not ok and time.time() - getattr(self, "_algo_warn", 0) > 300:
            self._algo_warn = time.time()
            log.error("MT5 'Algo Trading' button is OFF. No orders can be placed. Turn it ON in MT5 (top toolbar).")
        return ok

    # ---------------- high impact news ----------------
    def news_active(self):
        n = getattr(self, "news", None)
        if not n or not self._rule("news_protect", True):
            return None
        return n.active(int(self._rule("news_minutes_before", 30)), int(self._rule("news_minutes_after", 30)),
                        tuple(self._rule("news_currencies", ["USD"])), tuple(self._rule("news_impact", ["High"])))

    @locked
    def check_news(self):
        """News window: bot ke pending orders hatao aur WAITING mein wapas daalo (news ke baad dobara lagenge).
        news_open_positions: keep / close / breakeven."""
        title = self.news_active()
        if not title or not (mt5 and self.connected) or self.dry:
            return
        orders = [o for o in (mt5.orders_get() or []) if o.magic == self.cfg["MAGIC"]]
        for key, st in list(self.state.items()):
            mine = [o for o in orders if o.ticket in set(st.get("tickets", []))]
            if not mine:
                continue
            for o in mine:
                self._send({"action": mt5.TRADE_ACTION_REMOVE, "order": o.ticket})
            if len(mine) < len(st.get("tickets", [])):
                # kuch layers bhar chuki thin: baaqi pending hata do, signal dobara mat lagao (double na ho)
                st["tickets"] = [t for t in st.get("tickets", []) if t not in {o.ticket for o in mine}]
                st["pending"] = False
                log.warning("%s: NEWS (%s) - %d pending layer(s) removed (not placed again, trade already running).",
                            st.get("label"), title, len(mine))
                continue
            st["done"], st["pending"] = True, False
            if st.get("sig"):
                self.waiting.append({"label": st.get("label"), "msg_id": st.get("msg_id", key), "lot": st.get("lot"),
                                     "symbol": st["symbol"], "sig": st["sig"],
                                     "created": time.strftime("%Y-%m-%d %H:%M")})
            st["tickets"] = [t for t in st.get("tickets", []) if t not in {o.ticket for o in mine}]
            log.warning("%s: NEWS (%s) - pending order removed, will be placed again after news.", st.get("label"), title)
            self._reg(st.get("label"), "WAITING", note="news: order removed")
        self._save()
        self._drop_news_touched(title)
        self._save_waiting()
        mode = str(self._rule("news_open_positions", "keep")).lower()
        if mode in ("close", "breakeven"):
            for p in [p for p in (mt5.positions_get() or []) if p.magic == self.cfg["MAGIC"]]:
                if mode == "close":
                    log.warning("NEWS (%s): trade %s closed.", title, p.ticket)
                    self._close(p, p.volume)
                else:
                    buy = p.type == mt5.POSITION_TYPE_BUY
                    tick = mt5.symbol_info_tick(p.symbol)
                    in_profit = (tick.bid > p.price_open) if buy else (tick.ask < p.price_open)
                    if in_profit and p.sl != p.price_open:
                        self._send({"action": mt5.TRADE_ACTION_SLTP, "position": p.ticket, "symbol": p.symbol,
                                    "sl": p.price_open, "tp": p.tp, "magic": self.cfg["MAGIC"]})
                        log.warning("NEWS (%s): trade %s SL moved to breakeven.", title, p.ticket)

    def _drop_news_touched(self, title):
        """News ke waqt market jis WAITING signal ki entry tak aa gaya, woh signal waste: hamesha ke liye hatao."""
        if getattr(self, "_news_title", None) != title:      # nayi news window shuru
            self._news_title, self._news_start = title, time.time()
        mins = int((time.time() - self._news_start) / 60) + 2   # sirf news window ke M1 candles
        keep = []
        for w in self.waiting:
            sig = w.get("sig") or {}
            entry, side = sig.get("entry"), sig.get("side")
            try:
                bars = mt5.copy_rates_from_pos(w["symbol"], mt5.TIMEFRAME_M1, 0, mins)
            except Exception:
                bars = None
            if entry is None or bars is None or len(bars) == 0:
                keep.append(w)
                continue
            lo = min(float(b["low"]) for b in bars)
            hi = max(float(b["high"]) for b in bars)
            touched = (side == "BUY" and lo <= entry) or (side == "SELL" and hi >= entry)
            if touched:
                log.warning("%s: price reached entry %s during news (%s). Signal wasted, will not be placed again.",
                            w.get("label"), title, entry)
                self._reg(w.get("label"), "NEWS WASTE", note=title)
            else:
                keep.append(w)
        self.waiting = keep

    ALERT = ("SKIP", "FAIL", "DUPLICATE", "PAST", "MISSED", "CANCELLED", "CLOSED SL", "NEWS WASTE")

    def _reg(self, label, status, sig=None, sym=None, note=""):
        """Signal register: har signal aur uska aakhri haal save karo (app aur cloud dono mein dikhta hai)."""
        if not label:
            return
        r = self.register.get(label) or {"label": label, "created": time.strftime("%Y-%m-%d %H:%M")}
        if sig is not None:
            r.update({"symbol": sym or sig.symbol, "side": sig.side, "entry": sig.entry, "sl": sig.sl,
                      "tp": (sig.tps or [None])[0], "zone": list(sig.entry_range) if sig.entry_range else None})
            if getattr(sig, "be_pips", None):
                r["be_pips"] = sig.be_pips
        r["status"] = status
        if note:
            r["note"] = note
        r["updated"] = time.strftime("%Y-%m-%d %H:%M")
        r["updated_ts"] = int(time.time())
        r.setdefault("created_ts", int(time.time()))
        self.register[label] = r
        if status in self.ALERT and not label.startswith("TEST"):
            num = f" #{r['num']}" if r.get("num") else ""
            alert(f"{label}{num}: {status}" + (f" ({note})" if note else ""), key=f"{label}:{status}", every=3600)
        save_json(self.f_reg, self.register, indent=1)

    def _set_meta(self, label, meta):
        """Signal ka channel, number, setup name, accuracy register mein."""
        r = self.register.get(label) or {"label": label, "created": time.strftime("%Y-%m-%d %H:%M")}
        r.update({k: v for k, v in (meta or {}).items() if v not in (None, "", False)})
        self.register[label] = r

    @locked
    def find_label(self, channel, num, days=14, exclude=None, side=None):
        """Channel follow-up '#28 GOLD' / 'XAUUSD:17' -> hamara label (DFC-005). Number 14 din tak valid.
        side diya ho to sirf usi direction (BUY/SELL) wala signal."""
        if not channel or not num:
            return None
        cut = time.strftime("%Y-%m-%d %H:%M", time.localtime(time.time() - days * 86400))
        hits = [r for r in self.register.values() if isinstance(r, dict) and r.get("channel") == channel
                and str(r.get("num")) == str(num) and str(r.get("created", "")) >= cut
                and r.get("status") not in ("DUPLICATE", "SKIP", "FAIL", "UPDATED") and r.get("label") != exclude
                and (not side or not r.get("side") or r.get("side") == side)]
        hits.sort(key=lambda r: r.get("created", ""))
        return hits[-1]["label"] if hits else None

    USED = ("WAITING", "PENDING", "OPEN", "CLOSED", "MISSED", "NEWS WASTE", "INVALID", "CANCELLED",
            "EXIT BE", "FRIDAY CLEAN", "PAST")

    def _is_duplicate(self, sym, sig, label=None):
        """Har signal sirf ek dafa. True agar wohi symbol + side + entry pehle se WAITING / MT5 mein ho,
        ya pichle 7 din mein laga / miss / waste / invalid ho chuka ho."""
        same = lambda s2, side, entry: s2 == sym and side == sig.side and entry is not None \
            and abs(float(entry) - float(sig.entry)) < 0.05
        cut = time.strftime("%Y-%m-%d %H:%M", time.localtime(time.time() - 7 * 86400))
        me = self.register.get(label) or {}
        my_ch, my_num = me.get("channel"), me.get("num")
        for lb, r in self.register.items():
            if lb == label or not isinstance(r, dict) or str(r.get("created", "")) < cut:
                continue
            # Same channel, alag signal number = alag signal (entry same ho sakti hai, e.g. DFC #102 / #116)
            if my_ch and my_num and r.get("channel") == my_ch and r.get("num") and str(r.get("num")) != str(my_num):
                continue
            if any(str(r.get("status", "")).startswith(u) for u in self.USED) and \
                    same(r.get("symbol"), r.get("side"), r.get("entry")):
                return True
        for w in self.waiting:
            r = self.register.get(w.get("label")) or {}
            if my_ch and my_num and r.get("channel") == my_ch and r.get("num") and str(r.get("num")) != str(my_num):
                continue
            if same(w["symbol"], w["sig"].get("side"), w["sig"].get("entry")):
                return True
        if not (mt5 and self.connected):
            return False
        live = {o.ticket for o in (mt5.orders_get() or [])} | \
            {p.ticket for p in (mt5.positions_get() or [])} | {p.identifier for p in (mt5.positions_get() or [])}
        for st in self.state.values():
            if same(st.get("symbol"), st.get("side"), st.get("entry")) and set(st.get("tickets", [])) & live:
                return True
        return False

    # ---------------- test trade (sirf DEMO) ----------------
    @locked
    def test_trade(self, symbol="XAUUSD", lot=0.01, pips=100):
        """Check karne ke liye ek chhota market BUY, SL/TP +-100 pips. REAL account par kabhi nahi."""
        if self.dry or not (mt5 and self.connected):
            return "DRY RUN or MT5 off, test trade not placed"
        if mt5.account_info().trade_mode != mt5.ACCOUNT_TRADE_MODE_DEMO:
            log.warning("Test trade only runs on a DEMO account. Skipped.")
            return "REAL account, test trade not placed"
        sym = self.broker_symbol(symbol)
        if not sym:
            return f"{symbol} symbol not found"
        tick = mt5.symbol_info_tick(sym)
        pip = self._pip(sym)
        label = self.next_label("TEST")
        req = {"action": mt5.TRADE_ACTION_DEAL, "symbol": sym, "volume": float(lot), "type": mt5.ORDER_TYPE_BUY,
               "price": tick.ask, "sl": round(tick.ask - pips * pip, 2), "tp": round(tick.ask + pips * pip, 2),
               "deviation": self.cfg["SLIPPAGE_POINTS"], "magic": self.cfg["MAGIC"], "comment": f"{label}-TP1",
               "type_time": mt5.ORDER_TIME_GTC, "type_filling": self._filling(sym)}
        t = self._send(req)
        if not t:
            return "test trade failed (see log)"
        log.info("%s: TEST BUY %s %s @ %.2f SL %.2f TP %.2f", label, lot, sym, req["price"], req["sl"], req["tp"])
        return f"{label} BUY {lot} {sym} @ {req['price']:.2f} SL {req['sl']} TP {req['tp']}"

    # ---------------- new signal ----------------
    def _already_moved(self, sym, sig, since_ts):
        """Purana signal (app ke start se pehle aaya): entry lag chuki? ya bina entry TP1 tak gaya (miss)?"""
        import datetime as dt
        try:
            bars = mt5.copy_rates_range(sym, mt5.TIMEFRAME_M1, dt.datetime.fromtimestamp(since_ts, dt.timezone.utc),
                                        dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=5))
        except Exception:
            bars = None
        if bars is None or len(bars) == 0 or not sig.entry:
            return None
        buy = sig.side == "BUY"
        tp1 = next((t for t in sig.tps if t), None)
        near = float(self._rule("miss_near_pips", 10) or 10) * self._pip(sym)
        came_near = False
        for b in bars:                       # time order: pehle entry ke paas aaya, phir TP1 = miss
            lo, hi = float(b["low"]), float(b["high"])
            if (buy and lo <= sig.entry) or (not buy and hi >= sig.entry):
                return "TRIGGERED"
            if (buy and lo <= sig.entry + near) or (not buy and hi >= sig.entry - near):
                came_near = True
            if came_near and tp1 and ((buy and hi >= tp1) or (not buy and lo <= tp1)):
                return "MISSED"
        return None

    @locked
    def open_signal(self, sig, msg_id, lot=None, label=None, from_waiting=False, meta=None, since_ts=None):
        label = label or f"tg{msg_id}"
        if meta:
            self._set_meta(label, meta)
        meta = self.register.get(label) or {}
        sym = self.broker_symbol(sig.symbol)
        if not sym:
            self._reg(label, "SKIP", sig, None, "symbol not found")
            return
        if not from_waiting and meta.get("num"):
            # Sirf same direction wala purana signal. Channel kabhi naye SELL ko purane BUY ka number de deta hai
            # (DFC #149, 14 Dec): ulti direction = alag signal, purana cancel nahi hota.
            old = self.find_label(meta.get("channel"), meta.get("num"), exclude=label, side=sig.side)
            other = self.find_label(meta.get("channel"), meta.get("num"), exclude=label)
            if other and other != old:
                log.warning("%s: #%s %s but %s is #%s %s. Different direction = separate signal, both kept.",
                            label, meta.get("num"), sig.side, other, meta.get("num"),
                            (self.register.get(other) or {}).get("side"))
            o = self.register.get(old) or {}
            oz, nz = o.get("zone"), sig.entry_range
            ost = str(o.get("status", ""))
            if old and old != label and oz and nz and (abs(oz[0] - nz[0]) > 0.05 or abs(oz[1] - nz[1]) > 0.05) \
                    and ost != "OPEN" and not ost.startswith("CLOSED"):
                # Same number, naya zone = channel ne signal UPDATE kiya (typo fix / "use new limits")
                log.warning("%s: channel updated #%s zone %s -> %s. Old %s replaced.", label, meta.get("num"),
                            oz, list(nz), old)
                if ost in ("WAITING", "PENDING"):
                    self.followup(old, "INVALID", "zone updated by channel")
                self._reg(old, "UPDATED", note=f"replaced by {label} (new zone {nz[0]}-{nz[1]})")
                old = None
            if old and old != label:
                log.warning("%s: channel signal #%s already received (%s). Repost, not placed again.",
                            label, meta.get("num"), old)
                self._reg(label, "DUPLICATE", sig, sym, f"#{meta.get('num')} = {old}")
                return
        zmax = float(self._rule("max_zone_pips", 200) or 0)
        if zmax and sig.entry_range and (sig.entry_range[1] - sig.entry_range[0]) / self._pip(sym) > zmax:
            log.warning("%s: zone %s looks wrong (wider than %d pips, typo?). Skipped.", label, sig.entry_range, zmax)
            self._reg(label, "SKIP", sig, sym, f"zone wider than {zmax:.0f} pips (typo in signal?)")
            return
        if self.cfg["REQUIRE_SL"] and sig.sl is None:
            log.warning("No SL given, signal skipped: %s", sig)
            self._reg(label, "SKIP", sig, sym, "no SL")
            return
        if since_ts and sig.entry and mt5 and self.connected:
            moved = self._already_moved(sym, sig, since_ts)
            if moved == "TRIGGERED":
                log.info("%s: old signal, entry %s was already hit before. Skipped.", label, sig.entry)
                self._reg(label, "PAST", sig, sym, "entry already hit before app saw it")
                return
            if moved == "MISSED":
                log.info("%s: old signal, price already reached TP1 without entry. Skipped (missed).", label)
                self._reg(label, "MISSED", sig, sym, "TP1 reached before entry")
                return
        if not from_waiting and sig.entry and self._is_duplicate(sym, sig, label):
            log.warning("%s: this signal (%s %s @ %s) is already WAITING/placed. Not placed again.",
                        label, sig.side, sym, sig.entry)
            self._reg(label, "DUPLICATE", sig, sym, "already placed/waiting")
            return
        n = max(1, self.cfg["MAX_TPS"])
        if self._rule("single_trade_tp1", False):  # sirf ek trade, TP1 par, poora lot
            tps = [next((t for t in sig.tps if t), None)]
        elif getattr(sig, "tp_open", False):        # "TP3 Open": aakhri trade bina TP ke
            tps = sig.tps[: n - 1] + [None]
        else:
            tps = sig.tps[:n] or [None]

        if mt5:
            tick = mt5.symbol_info_tick(sym)
            info = mt5.symbol_info(sym)
            if tick is None or info is None or not tick.ask or not tick.bid:
                # MT5 se price nahi mili (connection gaya / market band): signal mat khoyo, WAITING mein retry
                log.warning("%s: no price from MT5 for %s right now, will retry.", label, sym)
                if from_waiting:
                    self._reg(label, "FAIL", sig, sym, "no price from MT5")
                else:
                    self._queue_retry(label, msg_id, lot, sym, sig, "no price from MT5, retrying")
                return
            spread_pts = (tick.ask - tick.bid) / info.point
            if self.cfg["MAX_SPREAD_POINTS"] and spread_pts > self.cfg["MAX_SPREAD_POINTS"]:
                log.warning("%s: spread %.0f points too high, will retry.", label, spread_pts)
                if from_waiting:
                    self._reg(label, "FAIL", sig, sym, f"spread {spread_pts:.0f} points too high")
                else:
                    self._queue_retry(label, msg_id, lot, sym, sig, f"spread {spread_pts:.0f} points too high, retrying")
                return
            market = tick.ask if sig.side == "BUY" else tick.bid
            if sig.entry and abs(market - sig.entry) / market > 0.1:
                log.warning("%s: entry %s is more than 10%% from market %.2f, not a valid signal. Skipped.",
                            label, sig.entry, market)
                self._reg(label, "SKIP", sig, sym, "entry more than 10% from market")
                return
        else:
            market = sig.entry or 0

        # Market ya pending? Agar price entry se bohat door ho to pending (limit) lagao.
        kind = sig.order_kind
        price = market
        if kind == "MARKET" and sig.entry and self.cfg["MAX_ENTRY_DEVIATION"] > 0:
            dev = abs(market - sig.entry)
            in_range = sig.entry_range and sig.entry_range[0] <= market <= sig.entry_range[1]
            if dev > self.cfg["MAX_ENTRY_DEVIATION"] and not in_range:
                if self.cfg["FAR_ENTRY_ACTION"] == "SKIP":
                    log.warning("Price %.5f is far from entry %.5f, skipped.", market, sig.entry)
                    self._reg(label, "SKIP", sig, sym, "price far from entry")
                    return
                kind = "LIMIT" if ((sig.side == "BUY") == (market > sig.entry)) else "STOP"
        if kind != "MARKET" and sig.entry:
            buy = sig.side == "BUY"
            # Price pehle hi SL ke paar hai: signal bekaar
            if mt5 and self.connected and sig.sl and ((buy and market <= sig.sl) or (not buy and market >= sig.sl)):
                log.warning("%s: price %.5f is already beyond SL %.5f, signal skipped.", label, market, sig.sl)
                self._reg(label, "SKIP", sig, sym, "price beyond SL")
                return
            # 150 pips wala rule: price door ho to MT5 mein order mat lagao, app mein WAITING rakho
            within = float(self._rule("place_within_pips", 0) or 0)
            news_now = self.news_active() or self.market_closed()
            if (within > 0 or news_now) and not from_waiting and mt5 and self.connected:
                dist = abs(market - sig.entry) / self._pip(sym)
                if dist > within or news_now:
                    if news_now:
                        log.info("%s: news time (%s), order will be placed later.", label, news_now)
                    import dataclasses
                    self.waiting.append({"label": label, "msg_id": msg_id, "lot": lot, "symbol": sym,
                                         "sig": dataclasses.asdict(sig), "created": time.strftime("%Y-%m-%d %H:%M")})
                    self._save_waiting()
                    self._reg(label, "WAITING", sig, sym, "news" if news_now else f"{dist:.0f} pips door")
                    log.info("%s WAITING: %s %s entry %s, price is %.0f pips away. Order will be placed within %s pips.",
                             label, sig.side, sym, sig.entry, dist, int(within))
                    return
            in_zone = sig.entry_range and sig.entry_range[0] <= market <= sig.entry_range[1]
            # Price pehle hi entry se behtar jagah par hai: limit order MT5 reject karega, market lagao
            already = (kind == "LIMIT" and ((buy and market <= sig.entry) or (not buy and market >= sig.entry))) \
                or (kind == "STOP" and ((buy and market >= sig.entry) or (not buy and market <= sig.entry)))
            if mt5 and (in_zone or already):
                log.info("Price %.5f is already at zone/entry, placing market order.", market)
                kind = "MARKET"
        if kind != "MARKET":
            price = sig.entry

        total = lot or self._lot(sym, sig.side, price, sig.sl)
        factor = float(self._rule("risky_lot_factor", 1) or 1)
        if meta.get("risky") and 0 < factor < 1:
            total = max(0.01, round(total * factor, 2))
            log.info("%s: channel ne RISKY kaha, lot %s (x%s).", label, total, factor)
        if label in self.register:
            self.register[label]["lot_total"] = total     # paper trade isi lot se (sab layers jama)
        lots = self._split(sym, total, len(tps))
        if len(lots) == 1 and len(tps) > 1:
            tps = [tps[0]]
        orders = [(lt, tp, kind, price) for lt, tp in zip(lots, tps)]

        # Layers (channel ka tareeqa): zone mein n barabar entries, near edge se far edge tak, lot n hisson mein
        n_lay = self._layers(meta.get("channel"))
        if n_lay > 1 and sig.entry_range and sig.order_kind == "LIMIT" and len(tps) == 1:
            buy = sig.side == "BUY"
            lo, hi = sig.entry_range
            near, far = (hi, lo) if buy else (lo, hi)
            llots = self._split(sym, total, n_lay)
            n_lay = len(llots)
            prices = self._layer_prices(meta.get("channel"), near, far, n_lay)
            each = str(self._rule("layer_tp", "each")).lower() == "each"
            orders = []
            for lt, lp in zip(llots, prices):
                tp = tps[0]
                if tp and each:                        # har layer ka TP us layer ki entry se (TP common far se)
                    tp = round(tp + (lp - far), 2)
                passed = mt5 and ((buy and market <= lp) or (not buy and market >= lp))
                orders.append((lt, tp, "MARKET" if passed else "LIMIT", market if passed else lp))
            log.info("%s: %d layers %s, lot %s each.", label, len(orders), prices, llots[0])

        tickets = []
        for i, (olot, tp, okind, oprice) in enumerate(orders, 1):
            if okind == "MARKET":
                otype = (mt5.ORDER_TYPE_BUY if sig.side == "BUY" else mt5.ORDER_TYPE_SELL) if mt5 else sig.side
                action = mt5.TRADE_ACTION_DEAL if mt5 else "DEAL"
            else:
                name = f"ORDER_TYPE_{sig.side}_{okind}"
                otype = getattr(mt5, name) if mt5 else name
                action = mt5.TRADE_ACTION_PENDING if mt5 else "PENDING"
            req = {
                "action": action, "symbol": sym, "volume": olot, "type": otype,
                "price": oprice, "deviation": self.cfg["SLIPPAGE_POINTS"],
                "magic": self.cfg["MAGIC"], "comment": f"{label}-TP{i}"[:31],
                "type_time": mt5.ORDER_TIME_GTC if mt5 else 0,
            }
            if mt5:
                req["type_filling"] = self._filling(sym)
            if sig.sl:
                req["sl"] = sig.sl
            if tp:
                req["tp"] = tp
            t = self._send(req)
            if t:
                tickets.append(t)
            self.session_log.append({
                "label": label, "time": time.strftime("%H:%M:%S"), "symbol": sym, "side": sig.side, "lot": olot,
                "price": oprice, "sl": sig.sl, "tp": tp,
                "status": ("DRY RUN" if self.dry else "OPEN") if t else "FAIL"})
        if tickets:
            kind = "MARKET" if all(o[2] == "MARKET" for o in orders) else "LIMIT"
            price = orders[0][3]
            tps = [o[1] for o in orders]
            self._reg(label, "PENDING" if kind != "MARKET" else "OPEN", sig, sym)
        elif not self.dry:
            why = "MT5 rejected the order: " + str(getattr(self, "last_fail", "") or "")
            self._reg(label, "FAIL", sig, sym, why)
            if not from_waiting:               # naya signal: khoyo mat, 1 min baad dobara (check_waiting)
                self._queue_retry(label, msg_id, lot, sym, sig, "retry: " + why)
        if tickets:
            first_tp = next((x for x in tps if x), None)
            # key = label (har channel ke message number alag hote hain: DFC #5123 aur ECLASS #5123 takra jate the)
            self.state[label] = {"symbol": sym, "entry": price, "tickets": tickets, "side": sig.side,
                                       "tp1": first_tp, "pending": kind != "MARKET", "label": label,
                                       "near_seen": False, "lot": total, "msg_id": msg_id, "login": self.login,
                                       "sig": __import__("dataclasses").asdict(sig)}
            self._save()

    def _queue_retry(self, label, msg_id, lot, sym, sig, note):
        """Signal abhi nahi lag saka: WAITING mein daalo, check_waiting 1 min baad dobara try karega."""
        if any(w.get("label") == label for w in self.waiting):
            return
        self.waiting.append({"label": label, "msg_id": msg_id, "lot": lot, "symbol": sym,
                             "sig": dataclasses.asdict(sig), "created": time.strftime("%Y-%m-%d %H:%M"),
                             "retry_after": time.time() + 60, "_seen": time.time()})
        self._save_waiting()
        self._reg(label, "WAITING", sig, sym, note)

    def _layer_prices(self, channel, near, far, n):
        """Layers ki entries. 'layers_at_start' {"DFC": 2}: pehli itni layers zone ke start (near edge) par,
        baaqi zone mein barabar faasle par far edge tak. 5 layers, 2 start par: near, near, 1/3, 2/3, far."""
        if n <= 1:
            return [round(near, 2)]
        k = (self._rule("layers_at_start", {}) or {}).get(channel or "", 1)
        try:
            k = max(1, min(n - 1, int(k)))
        except (TypeError, ValueError):
            k = 1
        rest = n - k                                  # near ke baad baaqi layers, aakhri far edge par
        return [round(near, 2)] * k + [round(near + (far - near) * j / rest, 2) for j in range(1, rest + 1)]

    def _layers(self, channel):
        """Kitni layers: rules 'layers_by_channel' {"ECLASS": 4}, warna 'layers' (1 = ek hi trade)."""
        local = os.getenv(f"LAYERS_{channel}", "").strip() if channel else ""   # Settings (VPS) pehle
        n = local or (self._rule("layers_by_channel", {}) or {}).get(channel or "", self._rule("layers", 1))
        try:
            return max(1, int(float(n or 1)))
        except (TypeError, ValueError):
            return 1

    def _filling(self, sym):
        fm = mt5.symbol_info(sym).filling_mode
        if fm & 1:
            return mt5.ORDER_FILLING_FOK
        if fm & 2:
            return mt5.ORDER_FILLING_IOC
        return mt5.ORDER_FILLING_RETURN

    # ---------------- management ----------------
    def _target_positions(self, cmd, reply_to):
        """Reply wale signal ke trades, warna symbol ke, warna is bot ke sab trades."""
        if self.dry:
            return [], []
        tickets = None
        hit = [st for st in self.state.values() if isinstance(st, dict) and str(st.get("msg_id")) == str(reply_to)] \
            if reply_to else []
        if hit:
            tickets = set(hit[-1].get("tickets", []))
        sym = self.broker_symbol(cmd.symbol) if cmd.symbol else None
        poss = [p for p in (mt5.positions_get() or []) if p.magic == self.cfg["MAGIC"]]
        ords = [o for o in (mt5.orders_get() or []) if o.magic == self.cfg["MAGIC"]]
        if tickets is not None:
            poss = [p for p in poss if p.ticket in tickets or p.identifier in tickets]
            ords = [o for o in ords if o.ticket in tickets]
        elif not self.cfg["COMMAND_APPLIES_TO_ALL"]:
            # Channels follow-up mein sirf "#28 GOLD" ya "XAUUSD:17" likhte hain, reply nahi karte.
            # Sirf symbol se sab GOLD trades band/BE karna khatarnak hai, is liye skip.
            log.warning("Command %s: unknown target signal (no reply). Skipped, no trade touched.", cmd.action)
            return [], []
        elif sym:
            poss = [p for p in poss if p.symbol == sym]
            ords = [o for o in ords if o.symbol == sym]
        elif cmd.action != "CLOSE_ALL":
            log.warning("Command %s: unknown target trade (no reply, no symbol). Skipped.", cmd.action)
            return [], []
        return poss, ords

    @locked
    def handle_command(self, cmd, reply_to=None):
        log.info("Command: %s (reply_to=%s)", cmd, reply_to)
        if self.dry:
            log.info("[DRY RUN] would apply command: %s", cmd)
            return
        poss, ords = self._target_positions(cmd, reply_to)
        for p in poss:
            if cmd.action in ("CLOSE", "CLOSE_ALL"):
                self._close(p, p.volume)
            elif cmd.action == "CLOSE_HALF":
                step = mt5.symbol_info(p.symbol).volume_step
                half = max(step, int(p.volume / 2 / step) * step)
                self._close(p, round(half, 2))
            elif cmd.action in ("BREAKEVEN", "MOVE_SL"):
                new_sl = p.price_open if cmd.action == "BREAKEVEN" else cmd.price
                self._send({"action": mt5.TRADE_ACTION_SLTP, "position": p.ticket,
                            "symbol": p.symbol, "sl": new_sl, "tp": p.tp, "magic": self.cfg["MAGIC"]})
        if cmd.action in ("CLOSE", "CLOSE_ALL"):
            for o in ords:
                self._send({"action": mt5.TRADE_ACTION_REMOVE, "order": o.ticket})

    def _close(self, p, vol):
        tick = mt5.symbol_info_tick(p.symbol)
        buy = p.type == mt5.POSITION_TYPE_BUY
        self._send({
            "action": mt5.TRADE_ACTION_DEAL, "symbol": p.symbol, "volume": vol, "position": p.ticket,
            "type": mt5.ORDER_TYPE_SELL if buy else mt5.ORDER_TYPE_BUY,
            "price": tick.bid if buy else tick.ask, "deviation": self.cfg["SLIPPAGE_POINTS"],
            "magic": self.cfg["MAGIC"], "comment": "tg-close", "type_filling": self._filling(p.symbol),
        })

    # ---------------- waiting signals (150 pips rule) ----------------
    @locked
    def check_waiting(self):
        """WAITING signals: price paas aaye to MT5 mein pending order lagao."""
        if not self.waiting or not mt5 or not self.connected:
            return
        from signal_parser import Signal
        if self.news_active() or self.market_closed():
            for w in self.waiting:            # bot chal raha hai, sirf ruka hua: "bot off" gap mat samjho
                w["_seen"] = time.time()
            return
        within = float(self._rule("place_within_pips", 0) or 0)
        keep = []
        for w in self.waiting:
            if w.get("hold_until") and time.time() < float(w["hold_until"]):
                w["_seen"] = time.time()          # weekend park: Monday open tak ruko
                keep.append(w)
                continue
            d = dict(w["sig"])
            if d.get("entry_range"):
                d["entry_range"] = tuple(d["entry_range"])
            sig = Signal(**d)
            bs = self.broker_symbol(w["symbol"]) if not mt5.symbol_info(w["symbol"]) else w["symbol"]
            if bs and bs != w["symbol"]:              # account badla (demo XAUUSD -> cent XAUUSDc)
                w["symbol"] = bs
                self._save_waiting()
            tick = mt5.symbol_info_tick(w["symbol"])
            if not tick:
                keep.append(w)
                continue
            now = time.time()
            last = w.get("_seen") or self._ts(w.get("created"))
            w["_seen"] = now
            if last and now - last > 300 and sig.entry:   # bot band tha: is dauran entry lag gayi / TP1 chala gaya?
                moved = self._already_moved(w["symbol"], sig, last)
                if moved == "TRIGGERED":
                    log.warning("%s: entry %s was hit while the bot was off. Removed from WAITING.", w["label"], sig.entry)
                    self._reg(w["label"], "PAST", note="entry hit while bot was off")
                    continue
                if moved == "MISSED":
                    log.warning("%s: price reached TP1 while the bot was off. Removed from WAITING.", w["label"])
                    self._reg(w["label"], "MISSED", note="TP1 reached while bot was off")
                    continue
            market = tick.ask if sig.side == "BUY" else tick.bid
            dist = abs(market - sig.entry) / self._pip(w["symbol"])
            if within <= 0 or dist <= within:
                if not self.algo_ok() or time.time() < w.get("retry_after", 0):
                    keep.append(w)
                    continue
                log.info("%s: price now %.0f pips away, placing order.", w["label"], dist)
                self.open_signal(sig, w["msg_id"], w.get("lot"), w["label"], from_waiting=True)
                if (self.register.get(w["label"]) or {}).get("status") == "FAIL":
                    w["tries"] = int(w.get("tries", 0)) + 1
                    if w["tries"] >= MAX_TRIES:                 # baar baar mana: ruk jao, user ko batao
                        self._reg(w["label"], "FAIL", note=f"gave up after {MAX_TRIES} tries: "
                                                           f"{getattr(self, 'last_fail', '') or 'MT5 rejected'}")
                        continue
                    w["retry_after"] = time.time() + 60          # MT5 ne mana kiya: signal mat khoyo, 1 min baad dobara
                    self._reg(w["label"], "WAITING", note=f"retry: {getattr(self, 'last_fail', '') or 'MT5 rejected'}")
                    keep.append(w)
            else:
                keep.append(w)
        if len(keep) != len(self.waiting):
            self.waiting = keep
            self._save_waiting()

    @staticmethod
    def _ts(created):
        try:
            return time.mktime(time.strptime(str(created), "%Y-%m-%d %H:%M"))
        except Exception:
            return None

    @locked
    def cancel_waiting(self, label):
        self.waiting = [w for w in self.waiting if w["label"] != label]
        self._save_waiting()
        log.info("%s removed from WAITING.", label)
        self._reg(label, "CANCELLED", note="cancelled manually")

    # ---------------- trade miss ----------------
    @locked
    def check_missed(self):
        """Price entry ke 10 pips paas aaya, order laga nahi, phir TP1 tak chala gaya = trade miss.
        Aise signal ke sab pending orders cancel kar do."""
        if self.dry or not mt5 or not self.connected:
            return
        poss, ords = self._live_lists()
        if poss is None:
            return
        orders = {o.ticket: o for o in ords if o.magic == self.cfg["MAGIC"]}
        if not orders:
            return
        changed = False
        for mid, info in self.state.items():
            if not isinstance(info, dict) or not info.get("pending") or not info.get("tp1"):
                continue
            mine = [orders[t] for t in info["tickets"] if t in orders]
            if not mine:
                continue
            tick = mt5.symbol_info_tick(info["symbol"])
            if not tick:
                continue
            px = tick.ask if info["side"] == "BUY" else tick.bid
            near = float(self._rule("miss_near_pips", 10) or 10)
            ch = str(info.get("label") or "").rsplit("-", 1)[0]
            near = float((self._rule("miss_pips_by_channel", {}) or {}).get(ch, near))
            if abs(px - info["entry"]) / self._pip(info["symbol"]) <= near:
                if not info.get("near_seen"):
                    info["near_seen"] = True
                    changed = True
                continue
            hit = tick.bid >= info["tp1"] if info["side"] == "BUY" else tick.ask <= info["tp1"]
            if hit and info.get("near_seen", True):
                log.warning("Trade missed: %s %s entry %s not filled and price reached TP1 %s. "
                            "%d pending order(s) cancel.", info["side"], info["symbol"], info["entry"],
                            info["tp1"], len(mine))
                for o in mine:
                    self._send({"action": mt5.TRADE_ACTION_REMOVE, "order": o.ticket})
                info["pending"] = False
                info["missed"] = True
                self._reg(info.get("label"), "MISSED", note="entry not filled, price reached TP1")
                changed = True
        if changed:
            self._save()

    # ---------------- breakeven ----------------
    @locked
    def check_breakeven(self, be_pips, pip_sizes=None):
        """Trade X pips profit mein chala jaye to SL entry (breakeven) par le aao. Sirf ek dafa."""
        if self.dry or not mt5 or not self.connected or not be_pips:
            return
        for p in (mt5.positions_get() or []):
            if p.magic != self.cfg["MAGIC"]:
                continue
            buy = p.type == mt5.POSITION_TYPE_BUY
            if p.sl and ((buy and p.sl >= p.price_open) or (not buy and p.sl <= p.price_open)):
                continue                                    # pehle hi breakeven ya behtar
            pip = self._pip(p.symbol)
            tick = mt5.symbol_info_tick(p.symbol)
            if not tick:
                continue
            gain = ((tick.bid - p.price_open) if buy else (p.price_open - tick.ask)) / pip
            lb = str(p.comment or "").rsplit("-TP", 1)[0]
            need = float((self.register.get(lb) or {}).get("be_pips") or be_pips)   # signal ka apna BE (E Class 80)
            if gain >= need:
                r = self._send({"action": mt5.TRADE_ACTION_SLTP, "position": p.ticket, "symbol": p.symbol,
                                "sl": p.price_open, "tp": p.tp, "magic": self.cfg["MAGIC"]})
                if r:
                    log.info("Breakeven: %s %s +%.0f pips, SL moved to entry %s", "BUY" if buy else "SELL",
                             p.symbol, gain, p.price_open)

    # ---------------- channel follow-ups ----------------
    def _live_for(self, label):
        """Is label ke MT5 positions aur pending orders."""
        if not (mt5 and self.connected):
            return [], []
        tk = set()
        for st in self.state.values():
            if isinstance(st, dict) and st.get("label") == label:
                tk |= set(st.get("tickets", []))
        pref = label + "-TP"
        poss = [p for p in (mt5.positions_get() or []) if p.magic == self.cfg["MAGIC"] and
                (p.ticket in tk or p.identifier in tk or (p.comment or "").startswith(pref))]
        ords = [o for o in (mt5.orders_get() or []) if o.magic == self.cfg["MAGIC"] and
                (o.ticket in tk or (o.comment or "").startswith(pref))]
        return poss, ords

    @locked
    def followup(self, label, action, text=""):
        """Channel ne signal number ke saath likha: INVALID / EXIT_BE / BE."""
        st_now = str((self.register.get(label) or {}).get("status", ""))
        if st_now not in ("WAITING", "PENDING", "OPEN", "DRY RUN", ""):
            log.info("%s: channel follow-up %s ignored, signal already %s.", label, action, st_now)
            return None
        log.warning("%s: channel follow-up %s (%s)", label, action, text.replace("\n", " ")[:80])
        if action == "CLOSE":
            if str((self.register.get(label) or {}).get("status", "")) not in ("WAITING", "PENDING", "OPEN"):
                return None                       # pehle hi band (TP/SL) ya laga hi nahi: kuch nahi
            r = self.close_label(label)
            self._reg(label, (self.register.get(label) or {}).get("status"), note="channel closed the trade")
            return r
        if action == "SL_UPDATE":
            return self._sl_update(label, text)
        if action in ("INVALID", "EXIT_BE"):
            before = len(self.waiting)
            self.waiting = [w for w in self.waiting if w.get("label") != label]
            if len(self.waiting) != before:
                self._save_waiting()
                log.info("%s removed from WAITING.", label)
        if self.dry:
            self._reg(label, "INVALID" if action == "INVALID" else (self.register.get(label) or {}).get("status", ""),
                      note=f"channel: {action} (dry run)")
            return
        poss, ords = self._live_for(label)
        if action in ("INVALID", "EXIT_BE"):
            for o in ords:
                self._send({"action": mt5.TRADE_ACTION_REMOVE, "order": o.ticket})
            if ords:
                log.info("%s: %d pending order(s) delete.", label, len(ords))
        for p in poss:
            buy = p.type == mt5.POSITION_TYPE_BUY
            tick = mt5.symbol_info_tick(p.symbol)
            in_profit = (tick.bid > p.price_open) if buy else (tick.ask < p.price_open)
            if action == "EXIT_BE":
                if in_profit:
                    self._close(p, p.volume)
                    log.info("%s: in profit, closed (exit at BE).", label)
                else:
                    self._send({"action": mt5.TRADE_ACTION_SLTP, "position": p.ticket, "symbol": p.symbol,
                                "sl": p.sl, "tp": p.price_open, "magic": self.cfg["MAGIC"]})
                    log.info("%s: TP set to entry, will close at breakeven.", label)
            elif action == "BE":
                if in_profit and p.sl != p.price_open:
                    self._send({"action": mt5.TRADE_ACTION_SLTP, "position": p.ticket, "symbol": p.symbol,
                                "sl": p.price_open, "tp": p.tp, "magic": self.cfg["MAGIC"]})
                    log.info("%s: SL moved to breakeven.", label)
                elif not in_profit:
                    log.info("%s: not in profit yet, cannot move to BE (SL unchanged).", label)
            elif action == "INVALID":
                log.info("%s: trade already running, INVALID only applies to pending. Trade left open.", label)
        if action == "INVALID" and not poss:
            self._reg(label, "INVALID", note="channel ne invalid / delete limit kaha")
        elif action == "EXIT_BE" and not poss:
            self._reg(label, "EXIT BE", note="channel ne exit kaha")
        else:
            self._reg(label, (self.register.get(label) or {}).get("status") or "OPEN", note=f"channel: {action}")

    def _sl_update(self, label, text):
        """Channel ne naya SL diya ("SL: 100 pips out from end of zone ... SL updated")."""
        import re
        r = self.register.get(label) or {}
        m = re.search(r"\bSL\b[^\n]*?(\d+(?:\.\d+)?)\s*PIPS?", text.upper())
        zone, side, sym = r.get("zone"), r.get("side"), r.get("symbol")
        if not (m and zone and side and sym):
            log.info("%s: SL update not understood, SL unchanged.", label)
            return
        buy = side == "BUY"
        new_sl = round((min(zone) - float(m.group(1)) * self._pip(sym)) if buy else (max(zone) + float(m.group(1)) * self._pip(sym)), 2)
        for w in self.waiting:
            if w.get("label") == label:
                w["sig"]["sl"] = new_sl
        self._save_waiting()
        if mt5 and self.connected and not self.dry:
            poss, ords = self._live_for(label)
            for o in ords:
                self._send({"action": mt5.TRADE_ACTION_MODIFY, "order": o.ticket, "price": o.price_open,
                            "sl": new_sl, "tp": o.tp, "type_time": o.type_time, "magic": self.cfg["MAGIC"]})
            for p in poss:
                self._send({"action": mt5.TRADE_ACTION_SLTP, "position": p.ticket, "symbol": p.symbol,
                            "sl": new_sl, "tp": p.tp, "magic": self.cfg["MAGIC"]})
        r["sl"] = new_sl
        self._reg(label, r.get("status") or "WAITING", note=f"channel updated SL to {new_sl}")
        log.warning("%s: channel updated SL -> %s", label, new_sl)

    @locked
    def keep_only(self, channel, nums):
        """Channel: 'sirf #63, #64, #65 valid, baaqi sab invalid' -> us channel ke baaqi WAITING + pending cancel."""
        nums = {str(n) for n in nums}
        labels = {w["label"] for w in self.waiting if str(w.get("label", "")).startswith(channel + "-")}
        labels |= {st.get("label") for st in self.state.values() if isinstance(st, dict) and st.get("pending")
                   and str(st.get("label", "")).startswith(channel + "-")}
        n = 0
        for lb in labels:
            if lb and str((self.register.get(lb) or {}).get("num")) not in nums:
                self.followup(lb, "INVALID", "channel: only " + ", ".join("#" + x for x in sorted(nums)) + " valid")
                n += 1
        return n

    @locked
    def cancel_channel_pending(self, channel):
        """Channel ne bina number 'delete all limits' kaha: us channel ke sab WAITING + pending hatao."""
        labels = {w["label"] for w in self.waiting if str(w.get("label", "")).startswith(channel + "-")}
        labels |= {st.get("label") for st in self.state.values() if isinstance(st, dict) and st.get("pending")
                   and str(st.get("label", "")).startswith(channel + "-")}
        for lb in labels:
            if lb:
                self.followup(lb, "INVALID", "delete all limits")
        return len(labels)

    @locked
    def close_label(self, label):
        """Web/app se: ek signal ka trade, pending ya waiting band."""
        self.waiting = [w for w in self.waiting if w.get("label") != label]
        self._save_waiting()
        poss, ords = self._live_for(label)
        if not self.dry:
            for o in ords:
                self._send({"action": mt5.TRADE_ACTION_REMOVE, "order": o.ticket})
            for p in poss:
                self._close(p, p.volume)
        self._reg(label, "CANCELLED" if not poss else "CLOSED", note="closed manually (web/app)")
        log.warning("%s closed manually: %d trade(s), %d pending.", label, len(poss), len(ords))
        return f"{label}: {len(poss)} trade(s) + {len(ords)} pending closed"

    @locked
    def close_all_bot(self):
        n = len(self.waiting)
        for w in self.waiting:
            self._reg(w.get("label"), "CANCELLED", note="close all (web/app)")
        self.waiting = []
        self._save_waiting()
        if self.dry or not (mt5 and self.connected):
            return f"{n} waiting removed (MT5 off / dry run)"
        ords = [o for o in (mt5.orders_get() or []) if o.magic == self.cfg["MAGIC"]]
        poss = [p for p in (mt5.positions_get() or []) if p.magic == self.cfg["MAGIC"]]
        for o in ords:
            self._send({"action": mt5.TRADE_ACTION_REMOVE, "order": o.ticket})
        for p in poss:
            self._close(p, p.volume)
        log.warning("CLOSE ALL (web/app): %d trade(s), %d pending, %d waiting closed.", len(poss), len(ords), n)
        return f"{len(poss)} trade(s) + {len(ords)} pending + {n} waiting closed"

    # ---------------- weekend (Friday clean, Monday 02:00 UTC) ----------------
    def market_closed(self):
        """Friday friday_close_utc ke baad se Monday monday_open_utc tak naye orders nahi."""
        if not self._rule("weekend_rule", True):
            return False
        import datetime as dt
        now = dt.datetime.utcnow()
        hm = lambda v: tuple(int(x) for x in str(v).split(":")[:2])
        fri = hm(self._rule("friday_close_utc", "20:00"))
        mon = hm(self._rule("monday_open_utc", "02:00"))
        wd, t = now.weekday(), (now.hour, now.minute)
        return (wd == 4 and t >= fri) or wd in (5, 6) or (wd == 0 and t < mon)

    def _monday_open_ts(self):
        """Agle Monday monday_open_utc ka waqt (unix ts). Weekend park kiye signals tab tak ruke rehte hain."""
        import datetime as dt
        h, m = (int(x) for x in str(self._rule("monday_open_utc", "02:00")).split(":")[:2])
        now = dt.datetime.utcnow()
        days = (7 - now.weekday()) % 7
        mon = (now + dt.timedelta(days=days)).replace(hour=h, minute=m, second=0, microsecond=0)
        if mon <= now:
            mon += dt.timedelta(days=7)
        return mon.replace(tzinfo=dt.timezone.utc).timestamp()

    def _park_pending(self, channel=None, note="weekend: limit removed, active again Monday"):
        """Bot ke pending orders MT5 se hatao aur signal WAITING mein rakho (agle hafte dobara lagega).
        channel diya ho to sirf us channel ke. Lock caller ke paas. Return: kitne signals park hue."""
        until = self._monday_open_ts()
        n = 0
        for w in self.waiting:
            if channel and not str(w.get("label", "")).startswith(channel + "-"):
                continue
            w["hold_until"] = until
        if not (mt5 and self.connected) or self.dry:
            self._save_waiting()
            return 0
        orders = {o.ticket for o in (mt5.orders_get() or []) if o.magic == self.cfg["MAGIC"]}
        live_p = {p.identifier for p in (mt5.positions_get() or [])}
        for key, st in self.state.items():
            if not isinstance(st, dict) or st.get("done") or not st.get("pending"):
                continue
            if channel and not str(st.get("label", "")).startswith(channel + "-"):
                continue
            tk = set(st.get("tickets", []))
            mine = tk & orders
            if not mine:
                continue
            for t in mine:
                self._send({"action": mt5.TRADE_ACTION_REMOVE, "order": t})
            st["pending"] = False
            if tk & live_p or len(mine) != len(tk) or not st.get("sig"):
                continue                      # koi layer bhar chuki: baqi limits hi hatao, signal park nahi
            st["done"] = True
            self.waiting.append({"label": st.get("label"), "msg_id": st.get("msg_id", key), "lot": st.get("lot"),
                                 "symbol": st["symbol"], "sig": st["sig"], "created": time.strftime("%Y-%m-%d %H:%M"),
                                 "_seen": time.time(), "hold_until": until})
            self._reg(st.get("label"), "WAITING", note=note)
            n += 1
        self._save()
        self._save_waiting()
        return n

    @locked
    def restore_friday_clean(self, lot_fn=None):
        """Purane version ne Friday ko signals delete kar diye the (FRIDAY CLEAN). weekend_keep_signals on ho to
        pichle Friday ke woh signals wapas WAITING mein (ek dafa). Friday ke baad entry lag chuki / TP1 chala gaya
        to check_waiting khud PAST / MISSED kar deta hai; channel ne INVALID kaha ho to status FRIDAY CLEAN nahi rehta."""
        if not (self._rule("weekend_rule", True) and self._rule("weekend_keep_signals", True)):
            return 0
        from signal_parser import Signal
        import dataclasses
        week_ago = time.time() - 7 * 86400
        have = {w.get("label") for w in self.waiting}
        until = self._monday_open_ts() if self.market_closed() else None
        n = 0
        for lb, r in list(self.register.items()):
            if not isinstance(r, dict) or r.get("status") != "FRIDAY CLEAN" or lb in have:
                continue
            if float(r.get("updated_ts") or 0) < week_ago or not (r.get("symbol") and r.get("side") and r.get("entry")):
                continue
            sig = Signal(symbol=r["symbol"], side=r["side"], order_kind="LIMIT", entry=float(r["entry"]),
                         entry_range=tuple(r["zone"]) if r.get("zone") else None,
                         sl=float(r["sl"]) if r.get("sl") else None, tps=[float(r["tp"])] if r.get("tp") else [],
                         be_pips=r.get("be_pips"))
            lot = None
            if lot_fn:
                try:
                    lot = lot_fn(r.get("channel"), r["symbol"])
                except Exception:
                    lot = None
            w = {"label": lb, "msg_id": r.get("msg_id") or lb, "lot": lot or r.get("lot_total"), "symbol": r["symbol"],
                 "sig": dataclasses.asdict(sig), "created": r.get("created") or time.strftime("%Y-%m-%d %H:%M"),
                 "_seen": float(r.get("updated_ts") or time.time())}   # Friday ke baad market ne kya kiya: check hoga
            if until:
                w["hold_until"] = until
            self.waiting.append(w)
            self._reg(lb, "WAITING", note="weekend signal restored for this week")
            n += 1
        if n:
            self._save_waiting()
            log.warning("WEEKEND: %d signal(s) deleted last Friday restored to WAITING (checked against price since "
                        "Friday before placing).", n)
        return n

    @locked
    def park_channel_pending(self, channel):
        """Friday shaam / weekend par channel ne 'delete all limits' kaha: signals khatam nahi, agle hafte ke liye park."""
        return self._park_pending(channel)

    def weekend_delete_is_park(self, text):
        """Weekend wala 'delete all limits' (sirf market band hone ki wajah se) = park. 'INVALID' likha ho to asal cancel."""
        if not (self._rule("weekend_rule", True) and self._rule("weekend_keep_signals", True)):
            return False
        if "INVALID" in str(text).upper():
            return False
        import datetime as dt
        now = dt.datetime.utcnow()
        return self.market_closed() or (now.weekday() == 4 and now.hour >= int(self._rule("weekend_park_from_utc", 16)))

    @locked
    def check_weekend(self):
        """Friday close par ek dafa: bot ke sab pending orders MT5 se hatao (channels bhi yahi kehte hain).
        Signals khoye nahi jaate: WAITING mein park, Monday monday_open_utc ke baad dobara lagte hain
        (channels: 'previous pending signals remain valid'). weekend_keep_signals=false = purana tareeqa (sab delete).
        Chalu trades nahi chhede jaate."""
        if not self.market_closed():
            return
        import datetime as dt
        d = dt.datetime.utcnow()
        if d.weekday() == 0:
            d -= dt.timedelta(days=3)
        key = "%d-%02d" % d.isocalendar()[:2]
        if self.counters.get("_weekend_clean") == key:
            return
        self.counters["_weekend_clean"] = key
        save_json(self.f_count, self.counters)
        if self._rule("weekend_keep_signals", True):
            m = self._park_pending()
            log.warning("WEEKEND: %d pending signal(s) removed from MT5; %d signal(s) kept in WAITING for next week. "
                        "Orders again after Monday %s UTC (if still valid).", m, len(self.waiting),
                        self._rule("monday_open_utc", "02:00"))
            return
        for w in self.waiting:
            self._reg(w.get("label"), "FRIDAY CLEAN", note="weekend: limit delete")
        n = len(self.waiting)
        self.waiting = []
        self._save_waiting()
        m = 0
        if mt5 and self.connected and not self.dry:
            for st in self.state.values():
                if not isinstance(st, dict):
                    continue
                for o in [o for o in (mt5.orders_get() or []) if o.magic == self.cfg["MAGIC"]
                          and o.ticket in set(st.get("tickets", []))]:
                    self._send({"action": mt5.TRADE_ACTION_REMOVE, "order": o.ticket})
                    m += 1
                    self._reg(st.get("label"), "FRIDAY CLEAN", note="weekend: limit delete")
                st["pending"] = False
            self._save()
        log.warning("FRIDAY CLEAN: %d pending order(s) + %d waiting deleted. New orders after Monday %s UTC.",
                    m, n, self._rule("monday_open_utc", "02:00"))

    # ---------------- results (setup accuracy ke liye) ----------------
    @locked
    def check_far_pending(self):
        """Pending order laga tha, market phir door chala gaya (150+ pips): order delete, signal wapas WAITING.
        Market dobara 100 pips (place_within_pips) ke andar aaye to order phir lagega."""
        far = float(self._rule("unplace_beyond_pips", 0) or 0)
        if not far or self.dry or not (mt5 and self.connected):
            return
        poss, ords = self._live_lists()
        if poss is None:
            return
        orders = {o.ticket: o for o in ords if o.magic == self.cfg["MAGIC"]}
        if not orders:
            return
        live_p = {p.identifier for p in poss}
        changed = False
        for key, st in self.state.items():
            if not isinstance(st, dict) or st.get("done") or not st.get("sig"):
                continue
            tk = set(st.get("tickets", []))
            mine = [orders[t] for t in tk if t in orders]
            if not mine or tk & live_p or len(mine) != len(tk):     # koi layer bhar gayi/band hui: mat chhedo
                continue
            tick = mt5.symbol_info_tick(st["symbol"])
            if not tick:
                continue
            px = tick.ask if st["side"] == "BUY" else tick.bid
            dist = abs(px - float(st["entry"])) / self._pip(st["symbol"])
            if dist < far:
                continue
            for o in mine:
                self._send({"action": mt5.TRADE_ACTION_REMOVE, "order": o.ticket})
            st["done"], st["pending"] = True, False
            self.waiting.append({"label": st.get("label"), "msg_id": st.get("msg_id", key), "lot": st.get("lot"),
                                 "symbol": st["symbol"], "sig": st["sig"], "created": time.strftime("%Y-%m-%d %H:%M"),
                                 "_seen": time.time()})
            self._reg(st.get("label"), "WAITING", note=f"market {dist:.0f} pips away, limit removed (placed again within "
                                                        f"{self._rule('place_within_pips', 100)} pips)")
            log.info("%s: market %.0f pips away, pending removed, back to WAITING.", st.get("label"), dist)
            changed = True
        if changed:
            self._save()
            self._save_waiting()

    @locked
    def check_layer_tp(self):
        """Layers: koi ek layer TP par band ho gayi (market sirf pehli line chhu kar TP gaya) to baaqi
        pending layers foran delete. Har 5 second."""
        if self.dry or not (mt5 and self.connected):
            return
        poss, ords = self._live_lists()
        if poss is None:
            return
        orders = {o.ticket: o for o in ords if o.magic == self.cfg["MAGIC"]}
        if not orders:
            return
        live_p = {p.identifier for p in poss}
        for st in self.state.values():
            if not isinstance(st, dict) or st.get("done") or len(st.get("tickets", [])) < 2:
                continue
            tk = set(st["tickets"])
            left = [orders[t] for t in tk if t in orders]
            if not left:
                continue
            closed = tk - set(orders) - live_p
            if not any(d.reason == mt5.DEAL_REASON_TP for t in closed
                       for d in (mt5.history_deals_get(position=t) or []) if d.entry == mt5.DEAL_ENTRY_OUT):
                continue
            for o in left:
                self._send({"action": mt5.TRADE_ACTION_REMOVE, "order": o.ticket})
            st["pending"] = False
            self._save()
            log.warning("%s: a layer hit TP, %d remaining pending layer(s) deleted.", st.get("label"), len(left))

    @locked
    def check_results(self):
        """PENDING -> OPEN jab fill ho, aur trade band hone par TP / SL / BE result register mein."""
        if self.dry or not (mt5 and self.connected):
            return
        if time.time() - getattr(self, "_res_t", 0) < 30:
            return
        self._res_t = time.time()
        poss, ords = self._live_lists()
        if poss is None:
            return                     # MT5 ne jawab nahi diya: "sab band ho gaye" mat samjho (double order ka khatra)
        live_p = {p.identifier for p in poss} | {p.ticket for p in poss}
        live_o = {o.ticket for o in ords}
        changed = False
        for st in self.state.values():
            if not isinstance(st, dict) or st.get("done") or not st.get("label"):
                continue
            lb = st["label"]
            tk = set(st.get("tickets", []))
            status = (self.register.get(lb) or {}).get("status", "")
            if tk & live_p:
                if status == "PENDING":
                    self._reg(lb, "OPEN", note="entry filled")
                continue
            if tk & live_o:
                continue
            outs = []
            for t in tk:
                outs += [d for d in (mt5.history_deals_get(position=t) or []) if d.entry == mt5.DEAL_ENTRY_OUT]
            if outs:
                pnl = sum(d.profit + d.swap + d.commission for d in outs)
                reasons = {d.reason for d in outs}
                entry = float(st.get("entry") or 0)
                if mt5.DEAL_REASON_TP in reasons:
                    res = "TP"
                elif mt5.DEAL_REASON_SL in reasons:
                    pip = self._pip(st["symbol"])
                    res = "BE" if abs(outs[-1].price - entry) <= 3 * pip else "SL"
                else:
                    res = "TP" if pnl > 0 else ("SL" if pnl < 0 else "BE")
                    if status in ("EXIT BE",) or abs(pnl) < 1:
                        res = "BE"
                r = self.register.get(lb) or {}
                r["result"], r["pnl"] = res, round(pnl, 2)
                self.register[lb] = r
                self._reg(lb, f"CLOSED {res}", note=f"P/L {pnl:+.2f}")
                log.info("%s: trade closed, result %s (%+.2f)", lb, res, pnl)
            elif status == "PENDING" and st.get("sig") and (
                    (st.get("login") and self.login and st["login"] != self.login)
                    or (not st.get("login") and not any(mt5.history_orders_get(ticket=t) for t in tk))):
                # Order is account mein kabhi tha hi nahi (demo -> cent switch): signal dobara WAITING mein
                self.waiting.append({"label": lb, "msg_id": st.get("msg_id"), "lot": st.get("lot"),
                                     "symbol": self.broker_symbol(st["symbol"]) or st["symbol"], "sig": st["sig"], "created": time.strftime("%Y-%m-%d %H:%M")})
                self._save_waiting()
                self._reg(lb, "WAITING", note="MT5 account changed, order will be placed again")
                log.warning("%s: pending order belongs to another MT5 account, will be placed again here.", lb)
            elif status == "PENDING":
                self._reg(lb, "CANCELLED", note="order no longer in MT5")
            st["done"] = True
            changed = True
        if changed:
            self._save()

    # ---------------- GUI helpers ----------------
    @locked
    def today_trades(self):
        """Aaj ke trades: MT5 history (asal) + is session ke DRY RUN / fail entries."""
        rows = []
        if mt5 and self.connected:
            import datetime as dt
            start = dt.datetime.combine(dt.date.today(), dt.time())
            deals = mt5.history_deals_get(start, dt.datetime.now() + dt.timedelta(days=1)) or []
            open_ids = {p.identifier for p in (mt5.positions_get() or []) if p.magic == self.cfg["MAGIC"]}
            for d in deals:
                if d.magic != self.cfg["MAGIC"] or d.entry != mt5.DEAL_ENTRY_IN:
                    continue
                closed = [x for x in deals if x.position_id == d.position_id and x.entry == mt5.DEAL_ENTRY_OUT]
                pnl = sum(x.profit + x.swap + x.commission for x in closed)
                rows.append({
                    "label": (d.comment or "").rsplit("-TP", 1)[0],
                    "time": time.strftime("%H:%M:%S", time.gmtime(d.time)), "symbol": d.symbol,
                    "side": "BUY" if d.type == mt5.DEAL_TYPE_BUY else "SELL", "lot": d.volume,
                    "price": d.price, "sl": None, "tp": None,
                    "status": "OPEN" if d.position_id in open_ids else f"CLOSED {pnl:+.2f}"})
            for o in (mt5.orders_get() or []):
                if o.magic != self.cfg["MAGIC"]:
                    continue
                rows.append({
                    "label": (o.comment or "").rsplit("-TP", 1)[0],
                    "time": time.strftime("%H:%M:%S", time.gmtime(o.time_setup)), "symbol": o.symbol,
                    "side": "BUY" if o.type in (mt5.ORDER_TYPE_BUY_LIMIT, mt5.ORDER_TYPE_BUY_STOP) else "SELL",
                    "lot": o.volume_current, "price": o.price_open, "sl": o.sl or None, "tp": o.tp or None,
                    "status": "PENDING"})
            rows += [r for r in self.session_log if r["status"] in ("DRY RUN", "FAIL")]
        else:
            rows = list(self.session_log)
        shown = {r.get("label") for r in rows} | {w.get("label") for w in self.waiting}
        today = time.strftime("%Y-%m-%d")
        redone = {(r.get("channel"), str(r.get("num"))) for r in self.register.values()
                  if isinstance(r, dict) and r.get("num") and r.get("status") not in ("SKIP", "DUPLICATE")}
        for lb, r in self.register.items():
            if lb in shown or r.get("status") in ("WAITING", "PENDING", "OPEN", "DUPLICATE"):
                continue
            if r.get("status") == "SKIP" and (r.get("channel"), str(r.get("num"))) in redone:
                continue                                    # baad mein dobara laga, purana skip mat dikhao
            if not str(r.get("updated", "")).startswith(today):
                continue
            rows.append({"label": lb, "time": str(r.get("updated", ""))[-5:], "symbol": r.get("symbol", "-"),
                         "side": r.get("side", "-"), "lot": "-", "price": r.get("entry"), "sl": r.get("sl"),
                         "tp": r.get("tp"), "status": r.get("status", "")})
        for w in self.waiting:
            sg = w["sig"]
            dist = " (weekend)" if self.market_closed() else ""
            rows.append({"label": w["label"], "time": w["created"][-5:], "symbol": w["symbol"],
                         "side": sg["side"], "lot": w.get("lot") or "-", "price": sg.get("entry"),
                         "sl": sg.get("sl"), "tp": (sg.get("tps") or [None])[0], "status": "WAITING" + dist})
        ticks = {}
        for r in rows:
            g = self.register.get(r.get("label")) or {}
            r["setup"] = g.get("setup") or "-"
            r["dist"] = None
            st = str(r.get("status", ""))
            if mt5 and self.connected and r.get("price") and (st.startswith("WAITING") or st == "PENDING"):
                sym = r.get("symbol")
                if sym not in ticks:
                    ticks[sym] = mt5.symbol_info_tick(sym)
                tick = ticks[sym]
                if tick:
                    px = tick.ask if r.get("side") == "BUY" else tick.bid
                    r["dist"] = int(round(abs(px - float(r["price"])) / self._pip(sym)))
        return rows

    def shutdown(self):
        if mt5 and self.connected:
            mt5.shutdown()
            self.connected = False
        _ACTIVE[0] = None


class MultiTrader:
    """Ek app, do MT5: har channel ka apna terminal (Settings: MT5_PATH_DFC / MT5_PATH_ECLASS).
    Bahar se bilkul Trader jaisa: channel / label dekh kar sahi Trader ko kaam deta hai, checks sab par chalte hain.
    Koi channel path na ho to sirf ek Trader (pehle jaisa)."""

    CHANNELS = ("DFC", "ECLASS")

    def __init__(self, cfg, env_get=None):
        env_get = env_get or (lambda k: "")
        clean = lambda p: (p or "").strip().strip('"')
        paths = {ch: clean(env_get(f"MT5_PATH_{ch}")) for ch in self.CHANNELS}
        main_path = clean(cfg.get("MT5_PATH")) or next((p for p in paths.values() if p), "")
        self.lock = _MT5_LOCK
        self.main = Trader(cfg, path=main_path)
        self.traders = [self.main]
        self.by_chan = {}
        by_path = {main_path.lower(): self.main}
        for ch, p in paths.items():
            if not p or cfg["DRY_RUN"]:
                continue
            if p.lower() not in by_path:
                by_path[p.lower()] = Trader(cfg, tag=ch, path=p)
                self.traders.append(by_path[p.lower()])
            self.by_chan[ch] = by_path[p.lower()]
        if len(self.traders) > 1:
            log.info("Two MT5 terminals: %s", ", ".join(
                f"{t.tag or 'main'} -> {t.path or 'default'}" for t in self.traders))

    # ---------- routing ----------
    def for_channel(self, channel):
        return self.by_chan.get(str(channel or "").upper(), self.main)

    def for_label(self, label):
        label = str(label or "")
        for t in self.traders:
            if label in t.register:
                return t
        return self.for_channel(label.rsplit("-", 1)[0] if "-" in label else "")

    def _all(self, name, *a, only_up=False, **k):
        out = []
        up = getattr(self, "_up", None)
        for t in self.traders:
            if only_up and up is not None and len(self.traders) > 1 and t not in up:
                continue
            try:
                out.append(getattr(t, name)(*a, **k))
            except MT5NotReady:
                raise
            except Exception:
                if len(self.traders) == 1:
                    raise
                log.exception("%s failed for %s MT5", name, t.tag or "main")
                out.append(None)
        return out

    @staticmethod
    def _sum(vals):
        nums = [v for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool)]
        return sum(nums) if nums else (vals[0] if vals else None)

    # channel wale
    def next_label(self, prefix):
        return self.for_channel(prefix).next_label(prefix)

    def find_label(self, channel, *a, **k):
        return self.for_channel(channel).find_label(channel, *a, **k)

    def keep_only(self, channel, nums):
        return self.for_channel(channel).keep_only(channel, nums)

    def cancel_channel_pending(self, channel):
        return self.for_channel(channel).cancel_channel_pending(channel)

    def park_channel_pending(self, channel):
        return self.for_channel(channel).park_channel_pending(channel)

    def handle_command(self, cmd, reply_to=None, channel=None):
        return self.for_channel(channel).handle_command(cmd, reply_to)

    # label wale
    def open_signal(self, sig, msg_id, *a, label=None, **k):
        return self.for_label(label).open_signal(sig, msg_id, *a, label=label, **k)

    def followup(self, label, *a, **k):
        return self.for_label(label).followup(label, *a, **k)

    def close_label(self, label):
        return self.for_label(label).close_label(label)

    def cancel_waiting(self, label):
        return self.for_label(label).cancel_waiting(label)

    # sab par
    def ensure_connected(self):
        """Har MT5 alag: jo terminal gaya hua hai us par checks ruk jate hain, doosra chalta rahe."""
        oks = self._all("ensure_connected")
        self._up = [t for t, ok in zip(self.traders, oks) if ok]
        return bool(self._up)

    def restore_friday_clean(self, lot_fn=None):
        return self._sum(self._all("restore_friday_clean", lot_fn))

    def close_all_bot(self):
        return self._sum(self._all("close_all_bot"))

    def today_trades(self):
        rows = []
        for v in self._all("today_trades"):
            rows.extend(v or [])
        return rows

    def algo_ok(self):
        with self.lock:
            oks = []
            for t in self.traders:
                t._activate()
                oks.append(t.algo_ok())
            return all(oks)

    def guarded(self, fn, *a, **k):
        """Seedha mt5 use karne wala kaam (paper trades): main MT5 par, lock ke sath."""
        with self.lock:
            self.main._activate()
            return fn(*a, **k)

    def shutdown(self):
        with self.lock:
            for t in self.traders:
                t.shutdown()

    def __getattr__(self, name):
        if name in ("main", "traders", "by_chan", "lock", "_up"):
            raise AttributeError(name)
        if name.startswith("check_"):                      # check_waiting, check_results ... sab Traders par
            return lambda *a, **k: self._sum(self._all(name, *a, only_up=True, **k))
        v = getattr(self.main, name)
        if callable(v):                                    # test_trade, market_closed, news_active ...
            def call(*a, **k):
                with self.lock:
                    self.main._activate()
                    return v(*a, **k)
            return call
        return v

    # ---------- GUI / sync ke liye mila hua data ----------
    @property
    def register(self):
        if len(self.traders) == 1:
            return self.main.register
        reg = {}
        for t in self.traders:
            reg.update(t.register)
        return reg

    @property
    def waiting(self):
        if len(self.traders) == 1:
            return self.main.waiting
        return [w for t in self.traders for w in t.waiting]

    @property
    def session_log(self):
        if len(self.traders) == 1:
            return self.main.session_log
        return [x for t in self.traders for x in t.session_log]

    @property
    def connected(self):
        return all(t.connected for t in self.traders)

    @property
    def account_text(self):
        if len(self.traders) == 1:
            return self.main.account_text
        return "  |  ".join(f"{t.tag or next((c for c, x in self.by_chan.items() if x is t), 'main')}: "
                            f"{t.account_text}" for t in self.traders)

    @property
    def rules(self):
        return self.main.rules

    @rules.setter
    def rules(self, v):
        for t in self.traders:
            t.rules = v

    @property
    def news(self):
        return getattr(self.main, "news", None)

    @news.setter
    def news(self, v):
        for t in self.traders:
            t.news = v
