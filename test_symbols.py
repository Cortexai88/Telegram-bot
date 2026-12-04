import sys, types; sys.path.insert(0, __import__('os').path.dirname(__file__) or '.')
import mt5_trader as m
from types import SimpleNamespace as N
def fake(names):
    f=types.SimpleNamespace(symbol_select=lambda c,b: c in names, symbols_get=lambda g: [N(name=n) for n in names if g.strip('*').upper() in n.upper()],
        symbol_info=lambda c: N() if c in names else None)
    return f
for acct, names in [("cent",["XAUUSDc","EURUSDc"]),("demo",["XAUUSD","EURUSD"]),("std-m",["XAUUSDm"]),("pro",["XAUUSD.pro"]),("r",["XAUUSDr"])]:
    m.mt5=fake(names)
    t=m.Trader.__new__(m.Trader); t.cfg={"SYMBOL_MAP":{},"SYMBOL_SUFFIX":""}
    res=[t.broker_symbol(x) for x in ("XAUUSD","XAUUSDc","XAUUSDm")]
    print(acct, res); assert all(r==names[0] for r in res), res
print("symbols OK")
for names in (["XAUUSD"],["XAUUSDc"],["XAUUSD.pro"]):
    m.mt5=fake(names); t=m.Trader.__new__(m.Trader); t.cfg={"SYMBOL_MAP":{},"SYMBOL_SUFFIX":""}
    for x in ("XAUUSD.pro","XAUUSDc","XAUUSD","XAUUSDm"):
        assert t.broker_symbol(x)==names[0], (x, names)
    t.waiting=[{"symbol":"XAUUSD.pro","sig":{"symbol":"XAUUSD"}},{"symbol":"XAUUSDc","sig":{}}]; t._save_waiting=lambda:None
    t._fix_waiting_symbols(); assert all(w["symbol"]==names[0] for w in t.waiting)
print("cross-account OK")
