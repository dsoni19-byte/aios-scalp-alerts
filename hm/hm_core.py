"""Hilega Milega option test, rules in PREREG.md. Pure functions: the caller supplies index minutes and option bars.
Past data only, no orders. No look-ahead: a signal uses completed candles; the option is bought at the next minute's open."""
import numpy as np

OPEN, LAST_MIN = 555, 929            # 09:15 .. 15:29
FIRST_ENTRY, LAST_ENTRY, EOD = 560, 840, 870
SETUPS = [(None, 3), (None, 5), (None, 15), (30, 3), (30, 5), (60, 15)]
CONFIRMS = ["none", "avg50", "vwap", "rsi50", "gap5", "all"]
EXITS = [("pct", 10, 10), ("pct", 20, 10), ("pct", 20, 20), ("pct", 30, 15), ("pct", 50, 25), ("pct", 100, 30),
         ("pts", 15, 15), ("pts", 30, 15), ("pts", 30, 30), ("pts", 60, 30)]
SPEC = {"BANKNIFTY": (100, 4 + 40 / 30), "NIFTY": (50, 2 + 40 / 65), "SENSEX": (100, 4 + 40 / 20)}  # strike step, fixed cost


def rsi(close, n=9):
    out = np.full(len(close), np.nan)
    if len(close) <= n:
        return out
    d = np.diff(close)
    up, down = np.maximum(d, 0), np.maximum(-d, 0)
    a, b = up[:n].mean(), down[:n].mean()
    for i in range(n, len(close)):
        if i > n:
            a, b = (a * (n - 1) + up[i - 1]) / n, (b * (n - 1) + down[i - 1]) / n
        out[i] = 100.0 if b == 0 else 100 - 100 / (1 + a / b)
    return out


def wma(x, n=21):
    out = np.full(len(x), np.nan)
    w = np.arange(1, n + 1, dtype=float)
    if len(x) >= n:
        out[n - 1:] = np.convolve(x, w[::-1], "valid") / w.sum()
    return out


def ema(x, n=3):
    out = np.full(len(x), np.nan)
    k, prev = 2 / (n + 1), None
    for i, v in enumerate(x):
        if not np.isnan(v):
            prev = v if prev is None else v * k + prev * (1 - k)
            out[i] = prev
    return out


def candles(days, spot, tf):
    """Continuous candle closes across days: arrays day_no, end_minute (first minute AFTER the candle), close."""
    dn, end, close = [], [], []
    for n, day in enumerate(days):
        bars = {}
        for m in sorted(spot[day]):
            if OPEN <= m <= LAST_MIN:
                bars[(m - OPEN) // tf] = spot[day][m]
        for k in sorted(bars):
            dn.append(n)
            end.append(OPEN + (k + 1) * tf)
            close.append(bars[k])
    return np.array(dn), np.array(end), np.array(close, float)


def indicators(close):
    s = rsi(close)
    red, green = wma(s), ema(s)
    state = np.where((s > red) & (s > green), 1, np.where((s < red) & (s < green), -1, 0))
    avg50 = np.full(len(close), np.nan)
    if len(close) >= 50:
        avg50[49:] = np.convolve(close, np.ones(50) / 50, "valid")
    return {"rsi": s, "red": red, "state": state, "avg50": avg50}


def day_average(spot_day):
    """{minute: average index price from the open up to and including that minute}."""
    out, total, n = {}, 0.0, 0
    for m in sorted(spot_day):
        if m >= OPEN:
            total, n = total + spot_day[m], n + 1
            out[m] = total / n
    return out


def signals(days, spot):
    """{(setup index, confirm index): {day_no: (entry minute, side +1 call / -1 put, index price)}} - first per day."""
    cache = {}
    for tf in {t for s in SETUPS for t in s if t}:
        dn, end, close = candles(days, spot, tf)
        cache[tf] = (dn, end, close, indicators(close))
    averages = [day_average(spot[d]) for d in days]
    out = {}
    for si, (high, low) in enumerate(SETUPS):
        dn, end, close, ind = cache[low]
        state = ind["state"]
        fresh = np.zeros(len(state), bool)
        fresh[1:] = (state[1:] != 0) & (state[1:] != state[:-1])
        if high:
            hdn, hend, _, hind = cache[high]
            # key orders candles in time across days; a higher candle counts only once it has closed
            at = np.searchsorted(hdn * 10000 + hend, dn * 10000 + end, "right") - 1
            bias = np.where(at >= 0, hind["state"][np.maximum(at, 0)], 0)
        for i in np.flatnonzero(fresh & (end >= FIRST_ENTRY) & (end <= LAST_ENTRY)):
            side, n, m = int(state[i]), int(dn[i]), int(end[i])
            if high and bias[i] != side:
                continue
            price = close[i]
            vw = averages[n].get(m - 1)
            ok = {"none": True,
                  "avg50": bool((price - ind["avg50"][i]) * side > 0),
                  "vwap": vw is not None and (price - vw) * side > 0,
                  "rsi50": bool((ind["rsi"][i] - 50) * side > 0),
                  "gap5": bool((ind["rsi"][i] - ind["red"][i]) * side >= 5)}
            ok["all"] = all(ok.values())
            for ci, name in enumerate(CONFIRMS):
                if ok[name]:
                    out.setdefault((si, ci), {}).setdefault(n, (m, side, float(price)))
    return out


def simulate(minute, o, h, l, c, entry_m, kind, target, stop):
    """One bought option: (entry, exit, how) or None. Stop is checked before target inside one minute."""
    i = np.searchsorted(minute, entry_m)
    if i >= len(minute) or minute[i] != entry_m or not o[i] > 0:
        return None
    j = np.searchsorted(minute, EOD)
    entry = o[i]
    tp = entry * (1 + target / 100) if kind == "pct" else entry + target
    sp = entry * (1 - stop / 100) if kind == "pct" else entry - stop
    hit_t = np.flatnonzero(h[i:j] >= tp - 1e-9)
    hit_s = np.flatnonzero(l[i:j] <= sp + 1e-9)
    t = hit_t[0] if hit_t.size else None
    s = hit_s[0] if hit_s.size else None
    if s is not None and (t is None or s <= t):
        k = i + s
        return entry, (min(o[k], sp) if k > i else sp), "stop"
    if t is not None:
        return entry, tp, "target"
    if j < len(minute) and minute[j] == EOD:
        return entry, o[j], "eod"
    if j > i and minute[j - 1] >= EOD - 5:
        return entry, c[j - 1], "eod"
    return None


def trades(ul, days, spot, books):
    """books[day]{('CE'|'PE', strike): (minute,o,h,l,c)}. Returns sig and net[(si,ci)] = array[day, CE/PE, exit]."""
    step, fixed = SPEC[ul]
    sig = signals(days, spot)
    net, done, missing = {}, {}, 0
    for key, per_day in sig.items():
        a = np.full((len(days), 2, len(EXITS)), np.nan, np.float32)
        for n, (m, _, price) in per_day.items():
            strike = int(round(price / step)) * step
            if (n, m, strike) not in done:
                cell = np.full((2, len(EXITS)), np.nan, np.float32)
                for ti, typ in enumerate(("CE", "PE")):
                    series = books.get(days[n], {}).get((typ, strike))
                    if series is None:
                        continue
                    for x, ex in enumerate(EXITS):
                        r = simulate(*series, m, *ex)
                        if r is None:
                            break
                        cell[ti, x] = r[1] - r[0] - fixed - 0.0015 * r[1]
                done[(n, m, strike)] = cell
            a[n] = done[(n, m, strike)]
        net[key] = a
    return sig, net


def chosen(sig_day, a, sides=None):
    """[day, exit] net points of the signalled side (or of the given sides, for the coin toss)."""
    out = np.full((a.shape[0], a.shape[2]), np.nan, np.float32)
    for n, (_, side, _) in sig_day.items():
        s = sides[n] if sides is not None else side
        out[n] = a[n, 0 if s > 0 else 1]
    return out


def stats(v):
    v = v[~np.isnan(v)]
    if len(v) < 2 or v.std(ddof=1) == 0:
        return len(v), float(v.mean()) if len(v) else 0.0, 0.0
    return len(v), float(v.mean()), float(v.mean() / (v.std(ddof=1) / np.sqrt(len(v))))


def search(days, sig, net, mask, sides=None):
    early = np.array([d < "2026-01-01" for d in days])
    rows = []
    for key in sorted(net):
        c = chosen(sig[key], net[key], sides)
        for x in range(len(EXITS)):
            a, b = stats(c[mask & early, x]), stats(c[mask & ~early, x])
            both = a[0] >= 30 and b[0] >= 30 and a[1] > 0 and b[1] > 0
            rows.append({"key": key, "x": x, "early": a, "later": b, "both": both, "passed": both and a[2] >= 2 and b[2] >= 2})
    return rows


def describe(sig, net, key, x, mask):
    v = chosen(sig[key], net[key])[mask, x]
    v = v[~np.isnan(v)].astype(float)
    high, low = SETUPS[key[0]]
    kind, target, stop = EXITS[x]
    unit = "%" if kind == "pct" else " pts"
    name = {"chart": f"{high}+{low} min" if high else f"{low} min", "confirm": CONFIRMS[key[1]], "target": f"+{target}{unit}", "stop": f"-{stop}{unit}"}
    if not len(v):
        return dict(name, trades=0)
    path = np.concatenate([[0], np.cumsum(v)])
    run = longest = 0
    for p in v:
        run = run + 1 if p <= 0 else 0
        longest = max(longest, run)
    return dict(name, trades=len(v), worst_pts=round(float(v.min())), worst_fall_pts=round(float((np.maximum.accumulate(path) - path).max())),
                longest_losing_run=longest, profit_trades_pct=round(100 * float((v > 0).mean())), avg_pts=round(float(v.mean()), 1),
                total_pts=round(float(v.sum())))


def study(ul, days, spot, books, first="2024-09-02", last="2026-11-09", runs=20):
    """Full result for one index. Days before `first` only warm up the indicator and give the older check."""
    sig, net = trades(ul, days, spot, books)
    main = np.array([first <= d <= last for d in days])
    old = np.array([d < first for d in days])
    rows = search(days, sig, net, main)
    rng = np.random.default_rng(20261208)
    luck = []
    for _ in range(runs):
        luck.append(sum(r["passed"] for r in search(days, sig, net, main, rng.choice([-1, 1], size=len(days)))))
    passed = [r for r in rows if r["passed"]]
    strongest = sorted((r for r in rows if r["both"]), key=lambda r: -min(r["early"][2], r["later"][2]))[:5]
    picks = {(r["key"], r["x"]): r for r in passed + strongest}
    cases = [{"passed": r["passed"], "t": [round(r["early"][2], 1), round(r["later"][2], 1)], "main": describe(sig, net, k, x, main),
              "older": describe(sig, net, k, x, old)} for (k, x), r in picks.items()]
    every = [r["early"][1] for r in rows if r["early"][0]] + [r["later"][1] for r in rows if r["later"][0]]
    return {"index": ul, "from": min(d for d, m in zip(days, main) if m), "to": max(d for d, m in zip(days, main) if m),
            "days": int(main.sum()), "older_days": int(old.sum()), "versions": len(rows), "passed": len(passed),
            "profit_in_both": sum(r["both"] for r in rows), "coin_toss_passed": luck,
            "median_version_avg_pts": round(float(np.median(every)), 1) if every else None, "cases": cases}
