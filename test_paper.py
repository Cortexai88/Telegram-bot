"""Paper trading simulator test (MT5 ke baghair)."""
import time
import paper

T0 = 1_764_806_400  # 2025-12-04 00:00 UTC


def bars(*hl):
    return [{"time": T0 + i * 60, "high": h, "low": l, "close": (h + l) / 2} for i, (h, l) in enumerate(hl)]


p = paper.plan({"side": "BUY", "zone": [3685.27, 3689.33], "sl": 3675.27, "tp": 3695.27})
assert p == {"side": "BUY", "entry": 3689.33, "sl": 3675.27, "tp": 3695.27}, p
s = paper.plan({"side": "SELL", "zone": [3731.0, 3727.0], "sl": 3741.0, "tp": 3721.0})
assert s["entry"] == 3727.0, s

# BUY: entry hit, phir TP
r = paper.simulate(p, bars((3692, 3690), (3690, 3689.0), (3696, 3690)), T0)
assert r["status"] == "TP" and r["exit"] == 3695.27, r
# BUY: entry hit, phir SL
r = paper.simulate(p, bars((3690, 3689), (3689, 3670)), T0)
assert r["status"] == "SL", r
# Ek bar mein SL + TP: SL (ihtiyaat)
r = paper.simulate(p, bars((3690, 3689), (3700, 3670)), T0)
assert r["status"] == "SL", r
# Entry ke paas aya (10 pips), fill nahi, phir TP1: MISSED
r = paper.simulate(p, bars((3694, 3690), (3696, 3691), (3690, 3680)), T0, near=1.0)
assert r["status"] == "MISSED", r
# Signal ke waqt price TP1 se upar, entry ke paas kabhi nahi aya: MISSED nahi, intezar
r = paper.simulate(p, bars((3720, 3710), (3715, 3700)), T0, near=1.0)
assert r["status"] == "WAITING", r
# Price TP1 se upar tha, phir neeche aa kar entry fill, phir TP
r = paper.simulate(p, bars((3720, 3700), (3700, 3689), (3696, 3690)), T0, near=1.0)
assert r["status"] == "TP", r
# Entry se pehle channel ne INVALID kaha
r = paper.simulate(p, bars((3694, 3691), (3694, 3691), (3690, 3680)), T0, cancel_ts=T0 + 120)
assert r["status"] == "CANCELLED", r
# Abhi khuli
r = paper.simulate(p, bars((3690, 3689), (3692, 3688)), T0)
assert r["status"] == "OPEN" and r["exit"] == 3690, r
# Signal se pehle ki bars nahi ginte
r = paper.simulate(p, bars((3690, 3600), (3692, 3690)), T0 + 120)
assert r["status"] == "WAITING", r
# SELL TP
r = paper.simulate(s, bars((3727.5, 3725), (3726, 3720)), T0)
assert r["status"] == "TP", r

assert paper.start_ts({"signal_time": "2025-12-04 00:00 UTC"}) == T0

book = {
    "DFC-1": {"channel": "DFC", "num": "1", "side": "BUY", "start_ts": time.time(), "created": "b",
              "status": "TP", "pips": 60, "money": 60.0, "lot": 0.1},
    "EC-1": {"channel": "ECLASS", "num": "2", "side": "SELL", "start_ts": time.time(), "created": "a",
             "status": "SL", "pips": -140, "money": -140.0, "lot": 0.1},
    "EC-2": {"channel": "ECLASS", "side": "SELL", "start_ts": time.time() - 40 * 86400, "created": "0",
             "status": "MISSED"},
}
reg = {"DFC-1": {"result": "TP", "pnl": 80.0}, "EC-1": {"result": "SL", "pnl": -280.4}}
rows = paper.rows(book, reg, 5)
assert [r["label"] for r in rows] == ["DFC-1", "EC-1", "EC-2"]
sm = paper.summary(rows, 5)
a = sm["today"]["ALL"]
assert (a["signals"], a["tp"], a["sl"], a["win"], a["pips"], a["money"], a["real_pnl"]) == \
    (2, 1, 1, 50, -80.0, -80.0, -200.4), a
assert sm["today"]["DFC"]["money"] == 60.0
assert sm["all"]["ECLASS"]["signals"] == 2 and sm["all"]["ECLASS"]["no_trade"] == 1
print("paper tests OK")
import datetime as _dt
d = _dt.date(2026, 12, 5)
assert paper.period_start("today", d) == d and paper.period_start("7d", d) == _dt.date(2026, 11, 29)
assert paper.period_start("1y", d) == _dt.date(2025, 12, 6) and paper.period_start("all", d).year == 1970
assert set(sm) == {k for k, _, _ in paper.PERIODS}
print("periods OK")
