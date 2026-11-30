from signal_parser import parse, resolve, Signal

samples = [
    "XAUUSD BUY @ 2350\nSL 2340\nTP1 2355\nTP2 2360\nTP3 2370",
    "🔥 GOLD SELL NOW 2352-2355\n❌ SL: 2362\n✅ TP: 2345\n✅ TP: 2338",
    "EURUSD Buy Limit 1.0850\nStop Loss 1.0820\nTake Profit 1.0900",
    "GBP/JPY SELL\nEntry: 191.20\nSL 191.80\nTP 190.50 190.00",
    "Move SL to entry",
    "Close XAUUSD now",
    "Close all trades",
    "Close half and set breakeven",
    "Good morning traders! Market is volatile today",
    "US30 BUY 39050 SL 38950 TP 39200",
    # E Class Premium format (pips)
    "XAUUSD: 40 (1)\n\nBUY LIMIT:3599-3595\n\nSL: OUT ZONE OF 100 PIPS\n\nTP.1 100PIPS\nTP:2 150PIPS\nTo:3 Open.\nUse Small lots only.",
    "XAUUSD: 39 (3)\n\nSELL LIMIT:3733-3737\n\nSL: OUT ZONE OF 100 PIPS\n\nTP.1 100PIPS\nTP:2 150PIPS\nTo:3 Open.\nUse Small lots only.",
]
for s in samples:
    r = parse(s)
    if isinstance(r, Signal):
        resolve(r)
    print(repr(s.splitlines()[0]), "->", r)

# E Class Premium check
r = resolve(parse(samples[-2]))
assert (r.side, r.order_kind, r.entry, r.sl, r.tps, r.tp_open) == ("BUY", "LIMIT", 3597.0, 3585.0, [3607.0, 3612.0], True), r
r = resolve(parse(samples[-1]))
assert (r.side, r.entry, r.sl, r.tps) == ("SELL", 3735.0, 3747.0, [3725.0, 3720.0]), r
print("E Class Premium format: OK")

# ---- follow-ups + setups (v1.7.0) ----
from signal_parser import signal_number, followup_action, detect_setup, is_risky
assert signal_number("XAUUSD: 40 (1)\nExit at Breakeven") == "40"
assert signal_number("#23GOLD delete limits") == "23"
assert followup_action("#28 GOLD\nDelete the limits") == "INVALID"
assert followup_action("XAUUSD:17 Exit at Breakeven") == "EXIT_BE"
assert followup_action("#40 GOLD still valid") is None
assert detect_setup("Filter from H4 setup. accuracy 95%") == ("H4 filter", "95%")
assert detect_setup("M30 setup.") == ("M30 setup", "")
assert detect_setup("The zone setup") == ("", "")
assert is_risky("Risky trade, use small lots")
from setups import setup_stats
st = setup_stats({"DFC-001": {"channel": "DFC", "setup": "H4 setup", "result": "TP"},
                  "DFC-002": {"channel": "DFC", "setup": "H4 setup", "result": "SL"}},
                 {"H4 setup": {"tp": 2, "sl": 0, "total": 3}})
assert st[0]["setup"] == "H4 setup" and st[0]["acc"] == 75 and st[0]["total"] == 5, st
print("Follow-ups + setups: OK")
