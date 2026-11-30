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


@dataclass
class Command:
    action: str                    # CLOSE / CLOSE_HALF / CLOSE_ALL / BREAKEVEN / MOVE_SL
    symbol: Optional[str] = None
    price: Optional[float] = None


def _norm(text: str) -> str:
    t = text.upper()
    # emojis / special chars hata do, sirf useful cheezein rakho
    t = re.sub(r"[^\w\s\.\-:@/,]", " ", t)
    t = t.replace(",", " ")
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


def parse(text: str, extra_aliases: Optional[dict] = None):
    """Signal, list[Command] ya None wapas karta hai."""
    aliases = dict(DEFAULT_ALIASES)
    if extra_aliases:
        aliases.update({k.upper(): v.upper() for k, v in extra_aliases.items()})
    t = _norm(text)
    symbol = find_symbol(t, aliases)

    # ---------- Management commands (ek message mein kai ho sakte hain) ----------
    cmds = []
    if re.search(r"\bCLOSE\s+(ALL|EVERYTHING)\b", t):
        cmds.append(Command("CLOSE_ALL", symbol))
    elif re.search(r"\b(CLOSE|BOOK|SECURE|TAKE)\s+(HALF|50|PARTIAL)", t):
        cmds.append(Command("CLOSE_HALF", symbol))
    elif re.search(r"\b(CLOSE|EXIT)\b", t) and not re.search(r"\b(BUY|SELL)\b", t):
        cmds.append(Command("CLOSE", symbol))
    m = re.search(r"\b(MOVE|SHIFT|CHANGE|SET)\s+(SL|STOP\s*LOSS)\s+(TO\s+)?" + NUM, t)
    if m:
        cmds.append(Command("MOVE_SL", symbol, float(m.group(4))))
    elif re.search(r"\b(SL|STOP\s*LOSS)\b.{0,25}\b(ENTRY|BE|BREAK\s*EVEN|BREAKEVEN)\b", t) \
            or re.search(r"\bBREAK\s*EVEN\b|\bBREAKEVEN\b", t):
        cmds.append(Command("BREAKEVEN", symbol))
    if cmds and not re.search(r"\b(BUY|SELL)\b", t):
        return cmds

    # ---------- New signal ----------
    side_m = re.search(r"\b(BUY|SELL|LONG|SHORT)\b(\s+(LIMIT|STOP))?", t)
    if not side_m or not symbol:
        return None
    side = {"LONG": "BUY", "SHORT": "SELL"}.get(side_m.group(1), side_m.group(1))
    kind = side_m.group(3) or "MARKET"

    sl = None
    m = re.search(r"\b(SL|S/L|STOP\s*LOSS|STOPLOSS)\b\s*[:@=\-]?\s*" + NUM, t)
    if m:
        sl = float(m.group(2))

    tps = []
    # "TP1 2355", "TP: 2345", "TP 190.50 190.00", "Take profit 2 1.0900"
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

    return Signal(symbol=symbol, side=side, order_kind=kind, entry=entry,
                  entry_range=rng, sl=sl, tps=tps)
