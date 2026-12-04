"""
Signal parser: Telegram message text ko structured signal mein badalta hai.

Samajhta hai:
  - Symbol (XAUUSD, GOLD, EURUSD, US30 ...) + SYMBOL_ALIASES
  - Direction: BUY / SELL (+ LIMIT / STOP => pending order)
  - Entry: "@ 2350", "entry 2350", "2350-2352" (range => average/near), ya "NOW"
  - SL: "SL 2340", "S/L: 2340", "stop loss 2340"
  - TP: "TP 2360", "TP1: 2360", "TP2 2370", "take profit 2380"
  - Management: "close", "close all", "close half", "SL to entry / breakeven / BE"
"""
import re
from dataclasses import dataclass, field
from typing import List, Optional

# Channel jo naam use karta hai -> broker ka asal symbol (suffix baad mein lagta hai)
DEFAULT_ALIASES = {
    "GOLD": "XAUUSD",
    "XAU": "XAUUSD",
    "SILVER": "XAGUSD",
    "XAG": "XAGUSD",
    "US30": "US30",
    "DOW": "US30",
    "DJ30": "US30",
    "NAS100": "NAS100",
    "NASDAQ": "NAS100",
    "US100": "NAS100",
    "SPX500": "SPX500",
    "US500": "SPX500",
    "BTC": "BTCUSD",
    "BITCOIN": "BTCUSD",
    "OIL": "USOIL",
    "WTI": "USOIL",
}

FX = ["EUR", "USD", "GBP", "JPY", "CHF", "AUD", "NZD", "CAD"]
NUM = r"(\d+(?:\.\d+)?)"


@dataclass
class Signal:
    symbol: str
    side: str                      # "BUY" / "SELL"
    order_kind: str = "MARKET"     # MARKET / LIMIT / STOP
    entry: Optional[float] = None
    entry_range: Optional[tuple] = None
    sl: Optional[float] = None
    tps: List[float] = field(default_factory=list)
    sl_pips: Optional[float] = None    # "SL: OUT ZONE OF 100 PIPS"
    tp_pips: List[float] = field(default_factory=list)   # "TP.1 100PIPS"
    tp_open: bool = False              # "TP3 Open" = ek trade bina TP ke
    be_pips: Optional[float] = None    # "SL to Breakeven: 80 Pips" (is signal ka apna BE)
    zone2: Optional[tuple] = None      # DFC do zone wala signal: "BUY ZONE 2: 4253-4250" (SL is ke end se)


@dataclass
class Command:
    action: str                    # CLOSE / CLOSE_HALF / CLOSE_ALL / BREAKEVEN / MOVE_SL
    symbol: Optional[str] = None
    price: Optional[float] = None


def _norm(text: str) -> str:
    t = text.upper()
    t = re.sub(r"#(\d+)([A-Z])", r"#\1 \2", t)          # "#23GOLD" -> "#23 GOLD"
    # emojis / special chars hata do, sirf useful cheezein rakho
    t = re.sub(r"[^\w\s\.\-:@/,]", " ", t)
    t = t.replace(",", " ")
    t = re.sub(r"\bSE\.?\s*(LIMIT)\b", r"SELL \1", t)      # "SE. LIMIT" -> "SELL LIMIT"
    return t


def find_symbol(t: str, aliases: dict) -> Optional[str]:
    # 1) FX pairs jaise EURUSD / EUR/USD / EUR-USD
    m = re.search(r"\b(%s)\s*[/\-]?\s*(%s)\b" % ("|".join(FX), "|".join(FX)), t)
    if m and m.group(1) != m.group(2):
        return m.group(1) + m.group(2)
    # 2) Metals/crypto pairs jaise XAUUSD, BTCUSD
    m = re.search(r"\b(XAU|XAG|BTC|ETH)\s*/?\s*(USD|USDT)\b", t)
    if m:
        return m.group(1) + "USD"
    # 3) Aliases (lambe naam pehle)
    for name in sorted(aliases, key=len, reverse=True):
        if re.search(r"\b%s\b" % re.escape(name), t):
            return aliases[name]
    return None


def _is_report(t: str) -> bool:
    """Result / performance report: '10 TP, 2 SL, 2 BE', 'Break Even with Profit: 5', 'PERFORMANCE'."""
    return bool(re.search(r"PERFORMANCE|RESULTS?\b|TOTAL\s+(SIGNALS|AREAS)", t)
                or len(re.findall(r"\b\d+\s*(?:TP|SL|BE)\b|\b(?:TP|SL|BE)\s*[:\-]?\s*\d+\s*$", t, re.M)) >= 2)


def parse(text: str, extra_aliases: Optional[dict] = None):
    """Signal, list[Command] ya None wapas karta hai."""
    aliases = dict(DEFAULT_ALIASES)
    if extra_aliases:
        aliases.update({k.upper(): v.upper() for k, v in extra_aliases.items()})
    t = _norm(text)
    symbol = find_symbol(t, aliases)

    # ---------- Management commands (ek message mein kai ho sakte hain) ----------
    cmds = []
    if len(t) > 220 or _is_report(t):
        pass                       # lamba message / result report ("10 TP, 2 SL, 2 BE") command nahi
    elif re.search(r"\bCLOSE\s+(ALL|EVERYTHING)\b", t):
        cmds.append(Command("CLOSE_ALL", symbol))
    elif re.search(r"\b(CLOSE|BOOK|SECURE|TAKE)\s+(HALF|50|PARTIAL)", t):
        cmds.append(Command("CLOSE_HALF", symbol))
    elif re.search(r"\b(CLOSE|EXIT)\b", t) and not re.search(r"\b(BUY|SELL)\b", t):
        cmds.append(Command("CLOSE", symbol))
    m = re.search(r"\b(MOVE|SHIFT|CHANGE|SET)\s+(SL|STOP\s*LOSS)\s+(TO\s+)?" + NUM, t)
    if len(t) > 220 or _is_report(t):
        pass
    elif m:
        cmds.append(Command("MOVE_SL", symbol, float(m.group(4))))
    elif re.search(r"\b(SL|STOP\s*LOSS)\b.{0,25}\b(ENTRY|BE|BREAK\s*EVEN|BREAKEVEN)\b", t) \
            or re.search(r"\bBREAK\s*EVEN\b|\bBREAKEVEN\b", t):
        cmds.append(Command("BREAKEVEN", symbol))
    if cmds and not re.search(r"\b(BUY|SELL)\b", t):
        return cmds

    # ---------- New signal ----------
    side_m = re.search(r"\b(BUY|SELL|LONG|SHORT)\b(\s+(LIMIT|STOP|ZONE))?", t)
    if not side_m or not symbol:
        return None
    side = {"LONG": "BUY", "SHORT": "SELL"}.get(side_m.group(1), side_m.group(1))
    kind = side_m.group(3) or "MARKET"
    if kind == "ZONE":                   # "SELL ZONE:4018-4021" = limit order zone par, market nahi
        kind = "LIMIT"

    sl, sl_pips = None, None
    m = re.search(r"\b(?:SL|S/L|STOP\s*LOSS|STOPLOSS)\b[^\n]*?" + NUM + r"\s*PIPS?\b", t)
    if m:
        sl_pips = float(m.group(1))
    else:
        m = re.search(r"\b(SL|S/L|STOP\s*LOSS|STOPLOSS)\b\s*[:@=\-]?\s*" + NUM, t)
        if m:
            sl = float(m.group(2))

    tps, tp_pips, tp_open = [], [], False
    # Line wise: "TP.1 100PIPS", "TP:2 150PIPS", "To:3 Open", "TP1 2355", "TP: 2345", "TP 190.50 190.00"
    tp_line = re.compile(r"^\s*(?:TP|T/P|TO|TARGET|TAKE\s*PROFIT)S?\s*[\.:\-]?\s*"
                         r"(?:(\d)\s*[\.:\-)](?!\d)\s*|(\d)\s+(?=\d|OPEN))?(.*)$")
    for line in t.splitlines():
        m = tp_line.match(line)
        if not m:
            continue
        rest = m.group(3).strip()
        if re.match(r"OPEN\b", rest):
            tp_open = True
            continue
        if not re.match(r"\d", rest):
            continue
        nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", rest.split("PIP")[0] if "PIP" in rest else rest)]
        if "PIP" in rest:
            tp_pips.extend(nums[:1])
        else:
            tps.extend(nums)
    if not tps and not tp_pips:   # ek line mein sab: "US30 BUY 39050 SL 38950 TP 39200"
        for m in re.finditer(r"\b(?:TP|T/P|TAKE\s*PROFIT|TARGET)(\d)?S?\b[ \t]*[:@=\-]?[ \t]*((?:\d+(?:\.\d+)?[ \t]*)+)", t):
            tps.extend(float(x) for x in m.group(2).split())
    entry, rng = None, None
    # Entry range: "2350-2352" ya "2350/2352" (buy/sell ke baad ya ENTRY ke baad)
    m = re.search(r"\b(BUY|SELL|LONG|SHORT|ENTRY|ZONE|@)\b[^\n]*?" + NUM + r"\s*[-/~]\s*" + NUM, t) \
        or re.search(r"@\s*" + NUM + r"\s*[-/~]\s*" + NUM, t)
    if m:
        a, b = float(m.groups()[-2]), float(m.groups()[-1])
        if sl is None or (a != sl and b != sl):
            rng = (min(a, b), max(a, b))
            entry = round((a + b) / 2, 5)
    if entry is None:
        m = re.search(r"(?:@|\bENTRY\b|\bAT\b|\bPRICE\b)\s*[:@=]?\s*" + NUM, t) \
            or re.search(r"\b(?:BUY|SELL|LONG|SHORT)(?:\s+(?:LIMIT|STOP|NOW))?\s+(?:[A-Z]+\s+)?" + NUM, t)
        if m:
            entry = float(m.group(1))

    be_pips = None
    tn = _no_if(t)     # "If this zone triggers before 5am then BE after +70 pips" = shart, signal ka BE nahi
    m = re.search(r"\b(?:BREAK\s*EVEN|BREAKEVEN|BE)\b\s*[:@=\-]?\s*(?:AT\s+|AFTER\s+)?" + NUM + r"\s*PIPS?\b", tn) \
        or re.search(r"\b(?:BREAK\s*EVENT?|BREAKEVEN|BE)\s+AFTER\s+(?:RUNNING\s+)?\+?\s*" + NUM + r"\s*PIPS?\b", tn)
    if m:
        be_pips = float(m.group(1))
    # Do zone: "BUY ZONE 1: 4259-4256 BUY ZONE 2: 4253-4250" / "2nd SELL ZONE :3735.50-3738.80"
    zone2 = None
    m = re.search(r"(?:\b(?:BUY|SELL)\s+ZONE\s*2|\b2ND\s+(?:BUY|SELL)\s+ZONE)\s*[:\-]?\s*" + NUM + r"\s*[-/~]\s*" + NUM, t)
    if m and rng and re.search(r"\bSL\b[^\n]*\b(2ND|SECOND|BELOW|UPPER|ABOVE)\s+(BUY\s+|SELL\s+)?ZONE", t):
        a, b = float(m.group(1)), float(m.group(2))
        zone2 = (min(a, b), max(a, b))
    if sl is not None and entry and sl < entry * 0.2:   # "SL:110" = 110 pips (price nahi)
        sl, sl_pips = None, sl
    return Signal(symbol=symbol, side=side, order_kind=kind, entry=entry,
                  entry_range=rng, sl=sl, tps=tps, sl_pips=sl_pips, tp_pips=tp_pips, tp_open=tp_open, be_pips=be_pips,
                  zone2=zone2)


def is_complete(sig) -> bool:
    """Asal naya signal: entry + SL + TP sab ho. Warna yeh TP report / follow-up hai ("#117 GOLD ... buy zone invalid")."""
    return bool(sig.entry and (sig.sl is not None or sig.sl_pips) and (sig.tps or sig.tp_pips or sig.tp_open))


DEFAULT_PIP = {"XAUUSD": 0.1, "XAGUSD": 0.01, "US30": 1.0, "NAS100": 1.0, "SPX500": 1.0,
               "BTCUSD": 1.0, "USOIL": 0.01}


def pip_size(symbol, overrides=None):
    # Broker suffix hatao: XAUUSDc / XAUUSDm / XAUUSD.a -> XAUUSD
    m = re.match(r"([A-Z]{6})[A-Za-z.+_]{0,3}$", symbol or "")
    if m and symbol not in (overrides or {}) and symbol not in DEFAULT_PIP:
        symbol = m.group(1)
    if overrides and symbol in overrides:
        return float(overrides[symbol])
    if symbol in DEFAULT_PIP:
        return DEFAULT_PIP[symbol]
    return 0.01 if symbol.endswith("JPY") else 0.0001


def resolve(sig, pip_overrides=None, zone_entry="middle", tp_from="entry"):
    """Pips wale SL/TP ko asal price mein badlo, aur zone mein entry price chuno.
    zone_entry: near = zone ki pehli edge (BUY: upar wali, SELL: neeche wali), middle, far."""
    if sig.entry_range:
        lo, hi = sig.entry_range
        buy = sig.side == "BUY"
        if zone_entry == "near":
            sig.entry = hi if buy else lo
        elif zone_entry == "far":
            sig.entry = lo if buy else hi
        else:
            sig.entry = round((lo + hi) / 2, 5)
    pip = pip_size(sig.symbol, pip_overrides)
    sgn = 1 if sig.side == "BUY" else -1
    if sig.sl is None and sig.sl_pips and sig.entry:
        # "OUT ZONE OF 100 PIPS": zone ki door wali edge se 100 pips aage
        base = (sig.entry_range[0] if sgn > 0 else sig.entry_range[1]) if sig.entry_range else sig.entry
        z2 = getattr(sig, "zone2", None)
        if z2:   # do zone: channel SL 2nd zone ke end se ginta hai ("use SL of below buy zone for all buy limits")
            base = min(base, z2[0]) if sgn > 0 else max(base, z2[1])
        sig.sl = round(base - sgn * sig.sl_pips * pip, 5)
    if sig.tp_pips and sig.entry:
        # tp_from "zone_end": channel TP pips zone ki door wali edge se ginta hai (DFC #104: 3613-3609, TP1 80 = 3617)
        base = sig.entry
        if tp_from == "zone_end" and sig.entry_range:
            base = sig.entry_range[0] if sgn > 0 else sig.entry_range[1]
        sig.tps = sig.tps + [round(base + sgn * p * pip, 5) for p in sig.tp_pips]
    return sig


# ---------------- channel follow-ups (signal number se) ----------------
def signal_number(text: str) -> Optional[str]:
    """'XAUUSD: 40 (1)' -> '40', '#95 GOLD' / 'GOLD #77' / '#23GOLD' -> '95' / '77' / '23'."""
    t = text.upper()
    m = re.search(r"XAUUSD\s*:\s*(\d{1,4})\b", t)
    if m:
        return str(int(m.group(1)))
    m = re.search(r"#\s*(\d{1,4})(?!\d)", t)
    if m:
        return str(int(m.group(1)))
    return None


INVALID_RE = re.compile(r"\bINVALID\b|\bAVOID\s+(HERE|IT|THIS\s+(ZONE|AREA|SIGNAL|LEVEL|TRADE))\b|DELETE\s+(THE\s+|ALL\s+|BUYING\s+|SELLING\s+|BUY\s+|SELL\s+|YOUR\s+|REMAINING\s+)?LIMITS?|"
                        r"REMOVE\s+(THE\s+)?LIMITS?|DON.?T\s+ENTER|IGNORE\s+THIS")
VALID_ONLY_RE = re.compile(r"ONLY\s+(THESE\s+)?(ZONES|LEVELS|SIGNALS)\s+(ARE\s+|WILL\s+BE\s+)?VALID|ONLY\s+VALID\s+(LEVELS|ZONES|SIGNALS)|"
                           r"VALID\s+NOW\s+ONLY|HAVE\s+ONLY\s+THESE\s+(LEVELS|ZONES|SIGNALS)|"
                           r"REMAINING\s+ALL\s+(SIGNALS\s+|LEVELS\s+|ZONES\s+)?(ARE\s+|BECOME\s+)?INVALID|"
                           r"(OTHERS?|REMAINING)\s+(ALL\s+)?(SIGNALS\s+|LEVELS\s+)?(REMAINS?|ARE)\s+INVALID")


def _nums(s):
    return [str(int(x)) for x in re.findall(r"#\s*(\d{1,4})(?!\d)", s)]


def valid_only(text: str):
    """'Now only valid levels are #63,#64 and #65, remaining all invalid' -> ['63','64','65'] (baaqi sab cancel)."""
    t = text.upper()
    if not VALID_ONLY_RE.search(t):
        return None
    out = []
    for n in _nums(t):
        if n not in out:
            out.append(n)
    return out or None


def followup_numbers(text: str, action: Optional[str]):
    """Follow-up kis signal(s) ke liye: '#69 TP ... Again #68 & #70 are invalid now' -> INVALID ['68','70']."""
    t = text.upper()
    if action == "INVALID":
        out = []
        for part in re.split(r"[\n.,!‼️❗]+", t):
            if INVALID_RE.search(part):
                out += [n for n in _nums(part) if n not in out]
        if out:
            return out
    n = signal_number(text)
    return [n] if n else []


def _no_if(t: str) -> str:
    """Shart wale jumle ("IF ... THEN ...") hata do: woh abhi ka hukam nahi."""
    return "\n".join(x for x in re.split(r"[\n.!]+", t) if not re.search(r"\b(IF|AGR|AGAR)\b", x))


def followup_action(text: str) -> Optional[str]:
    """Signal number wale follow-up message ka matlab:
    INVALID  = limits delete / signal invalid / don't enter
    EXIT_BE  = trade breakeven par band karo
    CLOSE    = channel ne trade band kar di ("closed my trades", "closed all layers")
    SL_UPDATE= naya SL ("SL: 100 pips out from end of zone ... SL updated")
    BE       = SL breakeven par karo
    None     = TP report, 'still valid', ya kuch aur (kuch nahi karna)"""
    t = text.upper()
    # "if any H1 candle closes against ... then put break even" / "if it drops 100 pips then don't enter"
    # = shart (abhi kuch nahi karna): aise jumle chhor kar dekho
    now = _no_if(t)
    if INVALID_RE.search(now):
        return "INVALID"
    if re.search(r"STILL\s+(FRESH\s+AND\s+)?VALID", t):
        return None
    be_word = r"(BREAK\s*EVEN|BREAKEVEN|\bBE\b)"
    if re.search(r"\b(EXIT|CLOSE|CLOSED)\b[^\n]{0,40}" + be_word, now):
        return "EXIT_BE"
    if re.search(r"\bEXIT\s+NOW\b|\bEXIT\s+(NOW\s+)?(FROM\s+)?(THIS|THE)\s+TRADE\b|\bCLOSE\s+(IT|THIS\s+TRADE)\s+NOW\b", now):
        return "EXIT_BE" if re.search(be_word, t) else "CLOSE"
    if re.search(r"\bCLOSED?\s+(MY|THIS|ALL|THE|OUR)\b[^\n]{0,25}\b(TRADES?|LAYERS?|POSITIONS?)\b", now) \
            and not re.search(r"\bDON.?T\s+CLOSE", t):
        # "closed all our trades at no loss no profits" = breakeven par band
        return "EXIT_BE" if re.search(be_word + r"|NO\s+LOSS", now) else "CLOSE"
    if re.search(r"\bSL\b[^\n]*\d+\s*PIPS?\b", t) and re.search(r"\bSL\s+(IS\s+)?(UPDATED|CHANGED)\b|\bUPDATED?\s+SL\b|\bNEW\s+SL\b", t):
        return "SL_UPDATE"
    if re.search(r"\bPUT\s+BREAK\s*EVEN|\bBREAK\s*EVEN\s+(ON|AT)\b|\bSL\s+(MOVE\s+)?TO\s+(BE|ENTRY)\b|"
                 r"KO\s+BREAKEVEN|BREAKEVEN\s+KREN", now):
        return "BE"
    return None


DELETE_ALL_RE = re.compile(
    r"(DELETE|REMOVE|CANCEL)\s+(THE\s+)?ALL\s+(THE\s+)?(PENDING\s+)?(LIMITS?|ORDERS?|SIGNALS?|LEVELS?)|"
    r"PENDING\s+LIMITS?\W+(\w+\W+){0,3}DELETE|"
    r"\bALL\s+(PREVIOUS\s+|OLD\s+|OUR\s+|THE\s+)?(SIGNALS?|LEVELS?|ZONES?|AREAS?)\s+(ARE|IS|BECOME|BECAME)\s+(NOW\s+)?INVALID")


def delete_all(text: str) -> bool:
    """Bina number ke 'delete all pending limits' / 'Now all levels are invalid' / Urdu 'Pending Limits ... Delete'
    = is channel ke sab pending orders hatao. 'will be invalid' (baad mein) yahan nahi aata."""
    t = text.upper()
    if re.search(r"\bRULES?\b", t):      # "trading rules: ... delete all limits every night" = rule list, abhi ka hukam nahi
        return False
    t = "\n".join(x for x in re.split(r"[\n.!]+", _no_if(t)) if not re.search(r"\b(EVERY|ONCE|WHEN|NEVER)\b", x))
    return bool(DELETE_ALL_RE.search(t))


# ---------------- setup name (har signal ka setup) ----------------
SETUP_PATTERNS = [
    (r"PDC\s*3", "PDC 3"), (r"FLOW\s+REVERSAL|\bFR\s+SETUP", "Flow Reversal"), (r"H4\s+2ND\s+SETUP", "H4 2nd setup"),
    (r"FILTER\s+FROM\s+H4|H4\s+FILTER", "H4 filter"), (r"\bH4\s+SETUP", "H4 setup"), (r"\bH1\s+SETUP", "H1 setup"),
    (r"\bM30\s+SETUP", "M30 setup"), (r"\bM15\s+SETUP", "M15 setup"), (r"PRECISE\s+ZONE", "Precise zone"),
    (r"SNIPER", "Sniper"), (r"ENGULFING", "Engulfing"),
]


def detect_setup(text: str):
    """Signal text se (setup name, channel ki batayi accuracy). Naam na mile to ('', '')."""
    u = text.upper()
    name = next((n for p, n in SETUP_PATTERNS if re.search(p, u)), "")
    if not name:   # "H2 setup", "D1 setup" jaisa koi naya timeframe setup
        m = re.search(r"\b([MHDW]\d{1,2})\s+SETUP\b", u)
        if m:
            name = m.group(1) + " setup"
    acc = re.search(r"ACCURACY\s*[:\-]?\s*(\d{2,3})\s*%", u)
    return name, (acc.group(1) + "%" if acc else "")


def is_risky(text: str) -> bool:
    return bool(re.search(r"\bRISKY\b|SMALL\s+LOTS?|LOW\s+LOTS?|HIGH\s+RISK", text.upper()))
