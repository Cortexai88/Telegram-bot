"""
Signal rules: kaunse signals lene hain. GitHub repo ki rules.json se har 5 minute baad aate hain,
taake project mein Claude/aap app ko chhue bagair rules badal sakein. Internet na ho to aakhri
saved copy (rules_cache.json) use hoti hai.
"""
import datetime as dt
import json
import logging
import os
import re
import time
import urllib.request

from net import urlopen
from storage import save_json

from version import DEFAULT_REPO

log = logging.getLogger("rules")
CACHE = "rules_cache.json"
REFRESH_SEC = 300

DEFAULT_RULES = {
    "enabled": True,              # false = koi naya trade nahi (sirf close/SL commands chalenge)
    "allowed_symbols": [],        # khaali = sab. e.g. ["XAUUSD"]
    "blocked_symbols": [],
    "skip_keywords": [],          # message mein yeh lafz ho to skip, e.g. ["risky", "high risk"]
    "required_keywords": [],      # khaali na ho to inmein se koi lafz zaroori
    "symbol_aliases": {},         # channel ka naam -> asal symbol, e.g. {"GOLD": "XAUUSD"}
    "lot_per_symbol": {},         # e.g. {"XAUUSD": 0.02}; na ho to Settings wala lot
    "max_signals_per_day": 0,     # 0 = koi limit nahi
    "require_sl": True,
    "min_tps": 0,
    "only_market_orders": False,  # true = limit/stop signals skip
    "trading_hours_utc": [],      # e.g. [7, 20] = sirf 07:00-20:00 UTC
    "pip_size": {"XAUUSD": 0.1},  # pips wale signals ke liye: gold 1 pip = 0.1
    "zone_entry": "middle",       # zone mein entry: near / middle / far
    "cancel_if_tp1_before_entry": True,   # limit laga nahi aur price TP1 tak gaya = trade miss, cancel
    "breakeven_after_pips": 0,    # e.g. 70 = trade 70 pips profit mein ho to SL entry par
    "place_within_pips": 0,       # e.g. 150 = price entry se 150 pips ke andar aaye tab MT5 mein order lagao
    "miss_near_pips": 10,         # trade miss: price entry ke itne pips paas aa kar wapas TP1 tak jaye
    "single_trade_tp1": False,    # true = har signal par sirf ek trade, TP1 par, poora lot
    "news_protect": True,         # high impact news ke waqt pending orders hatao / naye mat lagao
    "news_minutes_before": 30,
    "news_minutes_after": 30,
    "news_currencies": ["USD"],
    "news_impact": ["High"],
    "news_open_positions": "keep", # keep / close / breakeven
    "channel_labels": {},         # channel naam ka hissa -> label, e.g. {"DOLLAR": "DFC", "E CLASS": "ECLASS"}
    "miss_pips_by_channel": {},   # e.g. {"DFC": 6, "ECLASS": 10}; na ho to miss_near_pips
    "weekend_rule": True,         # Friday close par sab limits delete, Monday open tak naye orders WAITING
    "friday_close_utc": "20:00",
    "monday_open_utc": "02:00",
    "weekend_keep_signals": True, # Friday par delete hue limits khatam nahi: WAITING mein park, Monday open ke baad dobara
    "weekend_park_from_utc": 16,  # Friday is ghante (UTC) ke baad channel ka "delete all limits" = park (INVALID likha ho to cancel)
    "risky_lot_factor": 1,        # channel "risky / small lot" kahe to lot x yeh (1 = band)
    "setup_history": {},
    "unplace_beyond_pips": 0,     # e.g. 150 = pending laga tha aur market itna door gaya to delete, wapas WAITING
    "layers": 1,                  # zone mein kitni entries (1 = ek trade near edge par)
    "layers_by_channel": {},      # e.g. {"ECLASS": 4, "DFC": 4}
    "layers_at_start": {},        # e.g. {"DFC": 2}: itni layers zone ke start (near edge) par, baaqi zone mein
    "layer_tp": "each",           # each = har layer ka TP uski entry se; common = sab ka ek TP
    "tp_from": "entry",           # TP pips kahan se: entry / zone_end (channel jaisa, zone ki door wali edge)
    "max_zone_pips": 200,         # is se bara zone = signal mein typo, skip + alert
    "day_start_utc_offset": 5,    # "aaj" kab se: Pakistan time (UTC+5) ki aadhi raat          # channel history se setup-wise TP/SL/BE (accuracy ke liye)
}


class Rules:
    def __init__(self):
        self.rules = dict(DEFAULT_RULES)
        self.source = "default"
        self.updated = 0.0
        self.version = ""
        self._today = None
        self._count = 0
        if os.path.exists(CACHE):
            try:
                self._apply(json.load(open(CACHE, encoding="utf-8")), "saved copy")
            except Exception:
                pass

    def url(self):
        r = (os.getenv("UPDATE_REPO") or DEFAULT_REPO).strip()
        return None if r.startswith("OWNER/") else f"https://raw.githubusercontent.com/{r}/main/rules.json"

    def _apply(self, data, source):
        merged = dict(DEFAULT_RULES)
        merged.update({k: v for k, v in data.items() if k in DEFAULT_RULES})
        self.rules, self.source = merged, source
        self.version = str(data.get("version", ""))

    def refresh(self, force=False):
        if not force and time.time() - self.updated < REFRESH_SEC:
            return
        self.updated = time.time()
        u = self.url()
        if not u:
            return
        try:
            req = urllib.request.Request(f"{u}?t={int(time.time())}", headers={"User-Agent": "FxSignalBot"})
            with urlopen(req, timeout=15) as resp:
                data = json.load(resp)
            old = self.version
            self._apply(data, "cloud")
            save_json(CACHE, data, indent=2)
            if self.version != old:
                log.info("New signal rules loaded (version %s)", self.version or "-")
        except Exception as e:
            log.warning("Could not load rules from cloud (%s). Using saved rules.", e)

    def aliases(self):
        return self.rules.get("symbol_aliases") or {}

    def check(self, sig, text):
        """(True, None) = trade lo; (False, wajah) = skip."""
        r = self.rules
        t = text.upper()
        if not r["enabled"]:
            return False, "trading disabled in rules (enabled=false)"
        if r["allowed_symbols"] and sig.symbol not in [s.upper() for s in r["allowed_symbols"]]:
            return False, f"{sig.symbol} not in allowed list"
        if sig.symbol in [s.upper() for s in r["blocked_symbols"]]:
            return False, f"{sig.symbol} is blocked"
        for k in r["skip_keywords"]:
            if re.search(r"\b%s\b" % re.escape(k.upper()), t):
                return False, f"skip lafz mila: '{k}'"
        if r["required_keywords"] and not any(k.upper() in t for k in r["required_keywords"]):
            return False, "required keyword not found"
        if r["require_sl"] and sig.sl is None:
            return False, "no SL given"
        if len(sig.tps) < int(r["min_tps"] or 0):
            return False, f"at least {r['min_tps']} TPs required"
        if r["only_market_orders"] and sig.order_kind != "MARKET":
            return False, "only market orders allowed"
        hrs = r["trading_hours_utc"]
        if hrs and len(hrs) == 2:
            h = dt.datetime.utcnow().hour
            if not (hrs[0] <= h < hrs[1]):
                return False, f"outside trading hours ({hrs[0]}-{hrs[1]} UTC)"
        today = dt.date.today()
        if today != self._today:
            self._today, self._count = today, 0
        if r["max_signals_per_day"] and self._count >= int(r["max_signals_per_day"]):
            return False, f"daily limit reached ({r['max_signals_per_day']} signals)"
        return True, None

    def taken(self):
        self._count += 1

    def pip_sizes(self):
        return self.rules.get("pip_size") or {}

    def summary(self):
        """Chalte rules, saaf English mein (app ka Rules button aur web dashboard)."""
        r = self.rules
        labels = list(dict.fromkeys((r.get("channel_labels") or {}).values())) or ["DFC", "ECLASS"]
        name = {"ECLASS": "E Class", "DFC": "DFC"}
        lay = []
        for ch in labels:
            n = os.getenv(f"LAYERS_{ch}", "").strip() or (r.get("layers_by_channel") or {}).get(ch, r.get("layers", 1))
            lot = os.getenv(f"LOT_{ch}", "").strip() or os.getenv("FIXED_LOT", "")
            k = (r.get("layers_at_start") or {}).get(ch)
            lay.append(f"{name.get(ch, ch)}: {n} layer(s){f' ({k} at zone start)' if k and str(n) not in ('1', '') else ''}"
                       f", lot {lot}")
        miss = r.get("miss_pips_by_channel") or {}
        out = [
            ("Entry", f"Zone {r.get('zone_entry')} edge. " + " · ".join(lay)),
            ("Take profit", ("TP1 only. " if r.get("single_trade_tp1") else "") + "Pips counted from the "
             + ("far zone edge (like the channel)" if str(r.get("tp_from")) == "zone_end" else "entry")
             + ("; each layer from its own entry" if r.get("layer_tp", "each") == "each" else "")),
            ("Stop loss", "As given in the signal (pips out of the zone)."),
            ("Breakeven", f"SL to entry at +{r.get('breakeven_after_pips')} pips, or the signal's own value if it gives one."),
            ("Pending orders", f"Placed when price is within {r.get('place_within_pips')} pips; removed (back to "
                               f"WAITING) if price goes {r.get('unplace_beyond_pips')}+ pips away."),
            ("After TP", "When any layer hits TP, the remaining pending layers are deleted."),
            ("Missed trade", "Price comes within " + ", ".join(f"{name.get(k, k)} {v}" for k, v in miss.items())
             + " pips of entry without filling, then reaches TP1: signal cancelled."),
            ("News", f"High-impact {', '.join(r.get('news_currencies') or [])}: {r.get('news_minutes_before')} min "
                     f"before, all pending removed" + (" and open trades closed" if r.get("news_open_positions") ==
                                                       "close" else "")
             + f"; trading resumes {r.get('news_minutes_after')} min after. Zones touched during news are never used."),
            ("Weekend", f"Friday {r.get('friday_close_utc')} UTC all limits removed from MT5"
                        + ("; the signals are kept and placed again from Monday " if r.get("weekend_keep_signals", True)
                           else "; new orders from Monday ") + f"{r.get('monday_open_utc')} UTC."),
            ("Channel messages", "Invalid / delete limits, breakeven, exit, close, SL update and edited signals "
                                 "are followed automatically."),
        ]
        return [{"rule": k, "text": v} for k, v in out]

    def tp_from(self):
        return str(self.rules.get("tp_from") or "entry").lower()

    def zone_entry(self):
        return str(self.rules.get("zone_entry") or "middle").lower()

    def label_prefix(self, title):
        t = (title or "").upper()
        for k, v in (self.rules.get("channel_labels") or {}).items():
            if k.upper() in t:
                return v
        words = re.findall(r"[A-Z0-9]+", t)
        return "".join(w[0] for w in words)[:5] or "SIG"

    def lot_for(self, symbol):
        v = (self.rules.get("lot_per_symbol") or {}).get(symbol)
        return float(v) if v else None
