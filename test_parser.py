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

# ---- full history replay audit 5 Dec 2026: every misread found in both channels ----
from signal_parser import delete_all

# E Class: "now risky area so avoid here" = don't enter (was ignored)
assert kind("XAUUSD:13\n\nMiss by 3 pips & market move 90+ pips now risky area so avoid here.✅") == "INVALID"
# "#117 invalid ... #116 still fresh and valid" -> only #117 cancelled (was ignored because of "still valid")
t = ("#117 GOLD(3636-3631.50)\n\nMissed our entries only by 4 pips and fly up for +120 pips now this buy zone is "
     "invalid ‼️\nDon’t enter here \n\n#116 GOLD(3631.50-3627.50)\nThis buy zone is still fresh and valid ✅")
assert kind(t) == "INVALID" and followup_numbers(t, "INVALID") == ["117"], followup_numbers(t, "INVALID")
assert kind("XAUUSD:28  \n Still valid✅") is None
# conditional "if it drops 100 pips then don't enter" = nothing now (was INVALID)
assert kind("#53 GOLD\n1st sell zone:4037-4040\n2nd sell zone:4043-4045\n\nIt’s missed our 1st sell zone by 4 pips and "
            "dropping for +80 pips, if it drop for +95-100pips then don’t enter in 1st sell zone(4037-4044)✅\n\n"
            "Agr market mzeed drop hogai phr 1st sell ignore kr k only 2nd sell zone main limits lagana") is None
# conditional break even (was BE: moved SL at once)
assert kind("Now market is near to our #53 \nSell zone(4148-4151)\n\nThis is an 2H sell zone and that’s why here we have "
            "to watch if any H1 candle close above from 4151 then don’t worry just put break even of your trades") is None
# "So exit now from this trade" at break even point (was a no-target command)
assert kind("#355 GOLD (4647-4650)\n\nCurrently gold now at break even point where no loss and no profits ☑️\n\n"
            "So exit now from this trade") == "EXIT_BE"
assert kind("#28 GOLD\n\nClosed at break even, no loss no profit 🤝") == "EXIT_BE"
assert kind("XAUUSD:17\nExit Now at Breakeven ✅") == "EXIT_BE"
assert kind("#68 GOLD (4164-4160)\n\nThis buy signal running in profits with all layers, so closed all layers here "
            "bcz market used potential from below buy zone") == "CLOSE"
# "Put BE on 4020 ... if market touched 4020 we exit at BE" = BE now
assert kind("#19 GOLD (4021-4018)\n\nPut Break even for this trade on 4020 for all trades and we will book profits from "
            "above trade\n\nIf market touched the price of 4020 we will exit from below trade at break even") == "BE"
# result / performance reports are not commands
for rpt in ["12 November Tak: Premium & Open Community mein total 19 areas share kiye gaye: 10 TP, 2 SL, 2 BE, aur 5 abhi "
            "pending hain market ai ni. Let's See.",
            "E CLASS FOREX 📊\n\nNovember Performance:\n- Take Profits (TP): 18\n- Break Even with Profit: 5\n- Stop Loss (SL): 4",
            "No fresh structure is making on the D1 and H4 timeframes, and all existing areas are tested.\n\nOnce the higher "
            "timeframes close with valid structure, more opportunities will develop, InshaAllah. I’ll share new areas accordingly."]:
    assert parse(rpt) is None, rpt
assert parse("Close half and set breakeven")      # short real command still works

# delete all pending (no number): was missed when the message was long or in Urdu
assert delete_all("Good Evening DFC Traders 👑\n\nA very heavy data is coming in 50mins from US which is called US NFP 🔥\n\n"
                  "It’s a very important data, it can shake the market 500-600 pips within seconds ⚡️\n\nSo, now no more "
                  "trades till Data release delete all pending limits and wait for my news levels, I will share my levels "
                  "for NFP right 20mins before the news In Sha Allah\n\nNow all levels are invalid ‼️")
assert delete_all("السلام علیکم ٹریڈرز،\n\nالحمدللہ، اس ہفتے کو 8 TP اور 0 SL کے ساتھ کلوز کر رہا ہوں۔ 📊\n\n"
                  "تمام لوگ اپنی Pending Limits لازمی Delete کر دیں۔")
assert delete_all("Good Afternoon Traders \n\nPrevious week’s all signals are invalid only follow new signals of this week ✅")
assert delete_all("So, delete all limits for all signals and I am sharing new levels for CPI")
# NOT now: future ("will become invalid"), rule lists
assert not delete_all("All our current levels will remain valid until 9:00 PM. After that, all levels will become invalid")
assert not delete_all("I’ll share fresh levels 20–30 minutes before the news. After that, only those levels will be valid, "
                      "and all previous levels will be invalid ✅")
assert not delete_all("*E-CLASS FoREX*\n\nYou have to follow some trading rules if You are Work on my Signals.\n\n"
                      "➡️Once market come close or skip our level almost 10 or less then 10 pips then Delete all limits.\n\n"
                      "➡️ Must delete all pending limits every night before market closing.")

# DFC two-zone signal: SL counted from the end of the 2nd zone (was from zone 1)
r = resolve(parse("#06 & #07 GOLD🔰🔰\n\nBUY ZONE 1: 4259-4256 BUY ZONE 2: 4253-4250\n\nSL: 80 pips out from 2nd buy zone\n"
                  "TP.1 100 PIPS, TP.2 150 PIPS AFTER TP.1 SL MOVE TO BE.\n\nHow to trade 👇🏻 Put buy Limits on both buy "
                  "zones and use SL of below buy zone for all buy limits."), None, "near", "zone_end")
assert (r.entry_range, r.entry, r.sl, r.zone2) == ((4256.0, 4259.0), 4259.0, 4242.0, (4250.0, 4253.0)), r
r = resolve(parse("#71 GOLD📉☑️\n\nSELL ZONE 1:3856.50-3860.50\nSELL ZONE 2:3861.50-3865\nSL:90 pips out from end of 2nd zone\n\n"
                  "TP.1 80 PIPS, TP:2 130 PIPS, TP.3 OPEN"), None, "near", "zone_end")
assert (r.entry, r.sl) == (3856.5, 3874.0), r
r = resolve(parse("#79 GOLD\n\n1st SELL ZONE :3729.30-3732.80\n2nd SELL ZONE :3735.50-3738.80\nSL:90 pips out from end of 2nd zone\n"
                  "TP.1 80 PIPS, TP:2 130 PIPS, TP.3 OPEN"), None, "near", "zone_end")
assert (r.entry, r.sl) == (3729.3, 3747.8), r
# single zone with the template words "end of 2nd zone" -> SL from its own zone
r = resolve(parse("#54 GOLD✅\n\nSELL LIMITS:4041.80-4045.80\nSL:90 pips out from end of 2nd zone\n\nTP.1 90 PIPS, TP:2 130 PIPS"),
            None, "near", "zone_end")
assert (r.sl, r.zone2) == (4054.8, None), r
# two zones but SL not tied to the 2nd zone -> unchanged
r = resolve(parse("#27 & 28 GOLD🔰🔰\n\n1st BUY ZONE:4101.70-4097.70 \n2nd BUY ZONE:4087.50-4083.5 \nSL:110\n\n"
                  "TP.1 110 PIPS, TP:2 150 PIPS"), None, "near", "zone_end")
assert r.sl == 4086.7, r

# DFC "Must put break even after running +80 pips from the zone" = signal's own BE
assert parse("#126 GOLD📈✅\n\nBUY LIMIT:3602-3599\nSL:100 pips out from end of zone\n\nTP.1 90 PIPS, TP:2 130 PIPS, TP.3 OPEN\n"
             "AFTER TP.1 SL MOVE TO BE.\n\nMust put Break even after running +80 pips from the zone").be_pips == 80
assert parse("#62 GOLD✅\nSELL LIMIT:3901-3905\nSL:110 pips out from end of 2nd zone\nTP.1 110 PIPS, TP:2 130 PIPS\n"
             "Put BE after running +100 pips from the zone").be_pips == 100
# conditional BE is not the signal's BE
assert parse("#11 GOLD✅\n\nBUY LIMIT:4009.50-4005.50 \nSL:100 pips out from end of zone\n\nTP.1 100 PIPS, TP:2 150 PIPS\n\n"
             "2- If this zone trigger before 5:00am then must put break even after running +70 pips").be_pips is None
print("Full history replay (5 Dec 2026): OK")
