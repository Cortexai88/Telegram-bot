"""Setup-wise accuracy: channel history (rules.json 'setup_history') + bot ke apne results (signals_register.json)."""


def setup_key(setup, channel):
    return setup or f"{channel or '?'} (no name)"


def setup_stats(register, seed=None):
    """[{setup, tp, sl, be, other, total, acc, says}] - acc = TP / (TP + SL) %, BE alag gina jata hai."""
    st = {}

    def row(k):
        return st.setdefault(k, {"setup": k, "tp": 0, "sl": 0, "be": 0, "other": 0, "total": 0, "says": ""})

    for k, v in (seed or {}).items():
        r = row(k)
        for f in ("tp", "sl", "be", "other", "total"):
            r[f] += int(v.get(f, 0) or 0)
        r["says"] = v.get("says", "") or r["says"]
    for r0 in (register or {}).values():
        if not isinstance(r0, dict) or not r0.get("channel"):
            continue
        r = row(setup_key(r0.get("setup"), r0.get("channel")))
        r["total"] += 1
        res = r0.get("result")
        if res in ("TP", "SL", "BE"):
            r[res.lower()] += 1
        elif r0.get("status") in ("MISSED", "INVALID", "NEWS WASTE", "FRIDAY CLEAN"):
            r["other"] += 1
        if r0.get("setup_acc"):
            r["says"] = r0["setup_acc"]
    out = []
    for r in st.values():
        d = r["tp"] + r["sl"]
        r["acc"] = round(100 * r["tp"] / d) if d else None
        out.append(r)
    out.sort(key=lambda r: (-(r["acc"] if r["acc"] is not None else -1), -r["total"]))
    return out
