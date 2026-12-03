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

# ---- replay audit 2 Dec 2026: real channel messages ----
from signal_parser import is_complete, valid_only, followup_numbers


def kind(text):
    """Bot is message ko kya samjhega: SIGNAL / follow-up action / None."""
    r = parse(text)
    if isinstance(r, Signal) and is_complete(r):
        return "SIGNAL"
    if valid_only(text):
        return "ONLY_VALID"
    return followup_action(text)


# DFC #117: "zone invalid" message was read as a new signal, so the pending order stayed
t117 = ("#117 GOLD(3636-3631.50)\n\nMissed our entries only by 4 pips and fly up for +120 pips now this buy zone is "
        "invalid ‼️\nDon’t enter here")
assert kind(t117) == "INVALID" and followup_numbers(t117, "INVALID") == ["117"], kind(t117)
assert kind("#12 GOLD\n\nThis buy zone is invalid now and dont enter here") == "INVALID"
assert kind("#61 GOLD (3909.50-3913)\n\nMarket missed this zone from 2-3 pips and dropped very well, now don’t "
            "enter in this sell zone and ignore this sell zone.") == "INVALID"
# TP report with "GOLD(zone)" is not a new signal
assert kind("#101 GOLD(3574-3568)\n\nTP.1✅\nTP.2✅✅\n\nShared this buy zone yesterday") is None
# real signal stays a signal (has "SL MOVE TO BE" text inside)
t104 = ("#104 GOLD\n\nBUY LIMIT:3613-3609\nSL:90 pips out from end of zone\n\nTP.1 80 PIPS, TP:2 130 PIPS, "
        "TP.3 OPEN\nAFTER TP.1 SL MOVE TO BE.")
assert kind(t104) == "SIGNAL"
r = resolve(parse(t104), None, "near", "zone_end")
assert (r.entry, r.sl, r.tps[0]) == (3613.0, 3600.0, 3617.0), r          # TP1 from far zone edge, like the channel
# other numbers inside a TP report
t69 = ("#69 GOLD(3867-3869)\n\nTP.1✅\n\nTriggered all our 5 entries\n\nAgain informing #68 & #70 are invalid now "
       "delete your limits")
assert followup_numbers(t69, followup_action(t69)) == ["68", "70"]
t71 = ("#71 GOLD\n\nTP.1✅\n\nNote:\nNow don’t enter in 2nd sell zone of this signal and delete remaining "
       "limits of this signal, now only wait for fresh upar sell signal #72")
assert followup_numbers(t71, "INVALID") == ["71"]
# "only these are valid, remaining all invalid"
assert valid_only("Valid levels during the news\n\n#30,#39 and #40 are valid now only and remaining all levels are "
                  "invalid now") == ["30", "39", "40"]
assert valid_only("Now only valid levels are \n\n#63,#64 and #65  \n\nRemaining all levels are invalid now") == \
    ["63", "64", "65"]
assert valid_only("#06 & #07 GOLD\nTP.1\nNow don’t enter in 2nd buy zone #07") is None
# channel closed / SL updated
assert kind("#15 GOLD\n\nIt’s clearly saved SL from 5 pips and now still in profits so closed this trade") == "CLOSE"
assert kind("#36 GOLD(4181.50-4187.50)\n\nSL: 100 Pips out from end of zone\n\nSL updated before to trigger the zone") \
    == "SL_UPDATE"
# "SL:110" without the word pips = 110 pips
r = parse("#27 GOLD\nBUY ZONE:4101.70-4097.70\nSL:110\n\nTP.1 110 PIPS, TP:2 150 PIPS")
assert r.sl is None and r.sl_pips == 110, r
assert kind("XAUUSD:28  \n Still valid") is None
print("Replay audit cases: OK")

# ---- E Class format (3 Dec 2026): BE pips inside the signal ----
r = parse("XAUUSD: 9\nBUY LIMIT:3635-3631\nSL: OUT ZONE OF 100 PIPS\nTP:1. 100 Pips | SL to Breakeven: 80 Pips\n"
          "Tp:2. 150 Pips.\nCount from the zone's reverse point.")
resolve(r, None, "near", "zone_end")
assert (r.be_pips, r.sl, r.tps[0]) == (80.0, 3621.0, 3641.0), r
assert parse("#104 GOLD\nBUY LIMIT:3613-3609\nSL:90 pips out from end of zone\nTP.1 80 PIPS\n"
             "AFTER TP.1 SL MOVE TO BE.").be_pips is None
print("E Class BE pips: OK")
