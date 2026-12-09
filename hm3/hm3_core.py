"""NK's combined Hilega Milega concept for index option buying (PREREG.md). Past data only, no orders. Needs hm_core.py beside it.
No look-ahead: only candles completed at the decision minute are used; the option is bought at the next minute's open."""
import numpy as np

import hm_core as h

BIASES = ["B1", "B2", "B3"]
STOPS = ["prev_day", "day_so_far"]
EXITS = [("hm", 0), ("hm88", 0), ("pct", 20), ("pct", 30), ("pct", 50), ("pct", 100)]
VARIANTS = [(b, s, x) for b in range(3) for s in range(2) for x in range(len(EXITS))]
WINDOW = (620, 840)


class World:
    """Everything derived from index minutes of all days (continuous across days)."""

    def __init__(self, days, spot):
        self.days, self.spot = days, spot
        self.tf = {}
        for tf in (5, 15, 60):
            dn, end, close = h.candles(days, spot, tf)
            self.tf[tf] = (dn, end, close, h.indicators(close), dn * 10000 + end)
        self.avg = [h.day_average(spot[d]) for d in days]
        self.hi = [max(spot[d].values()) for d in days]
        self.lo = [min(spot[d].values()) for d in days]

    def last(self, tf, n, minute):
        """index of the latest candle of that length completed at or before `minute` of day n."""
        return int(np.searchsorted(self.tf[tf][4], n * 10000 + minute, "right")) - 1

    def signals(self):
        """{bias index: {day_no: (entry minute, direction, price)}}"""
        out = {b: {} for b in range(3)}
        dn5, end5, close5, _, _ = self.tf[5]
        for i in range(1, len(dn5)):
            n, e = int(dn5[i]), int(end5[i])
            if not WINDOW[0] <= e <= WINDOW[1] or n == 0 or (n in out[0] and n in out[1] and n in out[2]):
                continue
            avg = self.avg[n].get(e - 1)
            avg_prev = self.avg[n].get(int(end5[i - 1]) - 1) if dn5[i - 1] == n else None
            if avg is None or avg_prev is None:
                continue
            c, c0 = close5[i], close5[i - 1]
            i15, i60 = self.last(15, n, e), self.last(60, n, e)
            if i15 < 0 or i60 < 0:
                continue
            s15, s60 = self.tf[15][3]["state"][i15], self.tf[60][3]["state"][i60]
            for d in (1, -1):
                if s15 != d or s60 != d:
                    continue
                if not ((c - avg) * d > 0 and (c0 - avg_prev) * d <= 0):
                    continue
                sma = self.tf[60][3]["avg50"][i60]
                b2 = bool(not np.isnan(sma) and (c - sma) * d > 0)
                b3 = b2 and (c - (self.hi[n - 1] if d == 1 else self.lo[n - 1])) * d > 0
                for b, ok in ((0, True), (1, b2), (2, b3)):
                    if ok and n not in out[b]:
                        out[b][n] = (e, d, float(c))
        return out

    def exits(self, n, e, d, stop_kind):
        """Index-based exit events after minute e: (stop minute, hm flip minute, rsi 88 minute), None when not reached."""
        dn5, end5, close5, _, _ = self.tf[5]
        level = (self.lo[n - 1] if d == 1 else self.hi[n - 1]) if stop_kind == 0 else None
        if stop_kind == 1:
            before = [v for m, v in self.spot[self.days[n]].items() if m <= e]
            level = min(before) if d == 1 else max(before)
        stop = None
        lo, hi = np.searchsorted(self.tf[5][4], n * 10000 + e, "right"), np.searchsorted(self.tf[5][4], n * 10000 + h.EOD, "right")
        for i in range(lo, hi):
            if (close5[i] - level) * d < 0:
                stop = int(end5[i])
                break
        dn, end, _, ind, key = self.tf[15]
        lo, hi = np.searchsorted(key, n * 10000 + e, "right"), np.searchsorted(key, n * 10000 + h.EOD, "right")
        flip = r88 = None
        for i in range(lo, hi):
            if flip is None and ind["state"][i] == -d:
                flip = int(end[i])
            if r88 is None and ((ind["rsi"][i] >= 88) if d == 1 else (ind["rsi"][i] <= 12)):
                r88 = int(end[i])
        return stop, flip, r88


def option_trade(series, e, d, stop, flip, r88, exit_kind, ul):
    """series = (minute,o,h,l,c) of the bought option. Returns net points or None. Earliest of stop / exit signal / premium target."""
    m, o, hi, lo, c = series
    i = np.searchsorted(m, e)
    if i >= len(m) or m[i] != e or not o[i] > 0:
        return None
    j = np.searchsorted(m, h.EOD)
    entry = o[i]
    kind, val = EXITS[exit_kind]
    cuts = [x for x in (stop,) if x is not None]
    if kind == "hm" and flip is not None:
        cuts.append(flip)
    if kind == "hm88":
        cuts += [x for x in (flip, r88) if x is not None]
    cut = min(cuts) if cuts else None
    t_min = None
    if kind == "pct":
        hits = np.flatnonzero(hi[i:j] >= entry * (1 + val / 100) - 1e-9)
        t_min = int(m[i + hits[0]]) if hits.size else None
    if cut is not None and cut <= h.EOD and (t_min is None or cut <= t_min):
        k = np.searchsorted(m, cut)
        if k < len(m):
            price = o[k] if k > i else entry
            return price - entry - h.SPEC[ul][1] - 0.0015 * price
    if t_min is not None:
        price = entry * (1 + val / 100)
        return price - entry - h.SPEC[ul][1] - 0.0015 * price
    if j < len(m) and m[j] == h.EOD:
        price = o[j]
    elif j > i and m[j - 1] >= h.EOD - 5:
        price = c[j - 1]
    else:
        return None
    return price - entry - h.SPEC[ul][1] - 0.0015 * price


def trades(ul, world, books, sig):
    """net[(bias)] = array[day, direction slot (call, put), variant]; sig from world.signals()."""
    step = h.SPEC[ul][0]
    net, cache = {}, {}
    for b, per_day in sig.items():
        a = np.full((len(world.days), 2, len(STOPS) * len(EXITS)), np.nan, np.float32)
        for n, (e, d0, px) in per_day.items():
            strike = int(round(px / step)) * step
            for slot, d in ((0, 1), (1, -1)):
                typ = "CE" if d == 1 else "PE"
                series = books.get(world.days[n], {}).get((typ, strike))
                if series is None:
                    continue
                for s in range(2):
                    if (n, e, d, s) not in cache:
                        cache[(n, e, d, s)] = world.exits(n, e, d, s)
                    stop, flip, r88 = cache[(n, e, d, s)]
                    for x in range(len(EXITS)):
                        a[n, slot, s * len(EXITS) + x] = np.nan if (r := option_trade(series, e, d, stop, flip, r88, x, ul)) is None else r
        net[b] = a
    return net


def pick(per_day, a, sides=None):
    out = np.full((a.shape[0], a.shape[2]), np.nan, np.float32)
    for n, (_, d, _) in per_day.items():
        s = sides[n] if sides is not None else d
        out[n] = a[n, 0 if s > 0 else 1]
    return out


def search(days, sig, net, mask, sides=None):
    early = np.array([x < "2026-01-01" for x in days])
    rows = []
    for b in sorted(net):
        c = pick(sig[b], net[b], sides)
        for v in range(c.shape[1]):
            a_, b_ = h.stats(c[mask & early, v]), h.stats(c[mask & ~early, v])
            both = a_[0] >= 30 and b_[0] >= 30 and a_[1] > 0 and b_[1] > 0
            rows.append({"b": b, "v": v, "early": a_, "later": b_, "both": both, "passed": both and a_[2] >= 2 and b_[2] >= 2})
    return rows


def name(b, v):
    s, x = divmod(v, len(EXITS))
    kind, val = EXITS[x]
    return {"bias": BIASES[b], "stop": STOPS[s], "exit": {"hm": "15m HM flip", "hm88": "HM flip or RSI 88"}.get(kind, f"+{val}%") if kind != "pct" else f"+{val}%"}


def describe(sig, net, b, v, mask):
    x = pick(sig[b], net[b])[mask, v]
    x = x[~np.isnan(x)].astype(float)
    d = dict(name(b, v), trades=len(x))
    if len(x):
        path = np.concatenate([[0], np.cumsum(x)])
        run = longest = 0
        for p in x:
            run = run + 1 if p <= 0 else 0
            longest = max(longest, run)
        d.update(worst_pts=round(float(x.min())), worst_fall_pts=round(float((np.maximum.accumulate(path) - path).max())), longest_losing_run=longest,
                 profit_trades_pct=round(100 * float((x > 0).mean())), avg_pts=round(float(x.mean()), 1), total_pts=round(float(x.sum())))
    return d


def study(ul, days, spot, books, first="2024-09-02", last="2026-11-09", runs=20):
    world = World(days, spot)
    sig = world.signals()
    net = trades(ul, world, books, sig)
    main = np.array([first <= x <= last for x in days])
    old = np.array([x < first for x in days])
    rows = search(days, sig, net, main)
    rng = np.random.default_rng(20261209)
    luck = [sum(r["passed"] for r in search(days, sig, net, main, rng.choice([-1, 1], size=len(days)))) for _ in range(runs)]
    passed = [r for r in rows if r["passed"]]
    strongest = sorted((r for r in rows if r["both"]), key=lambda r: -min(r["early"][2], r["later"][2]))[:5]
    if not strongest:
        strongest = sorted((r for r in rows if r["early"][0] >= 30 and r["later"][0] >= 30), key=lambda r: -(r["early"][1] + r["later"][1]))[:5]
    picks = {(r["b"], r["v"]): r for r in passed + strongest}
    typical = [(r["early"][1] + r["later"][1]) / 2 for r in rows if r["early"][0] >= 30 and r["later"][0] >= 30]
    return {"index": ul, "from": first, "to": last, "days": int(main.sum()), "older_days": int(old.sum()), "versions": len(rows), "passed": len(passed),
            "profit_in_both": sum(r["both"] for r in rows), "coin_toss_passed": luck, "signals": {BIASES[b]: int(sum(1 for n in s if main[n])) for b, s in sig.items()},
            "median_version_avg_pts": round(float(np.median(typical)), 1) if typical else None,
            "cases": [{"passed": r["passed"], "t": [round(r["early"][2], 1), round(r["later"][2], 1)], "main": describe(sig, net, b, v, main), "older": describe(sig, net, b, v, old)}
                      for (b, v), r in picks.items()]}
