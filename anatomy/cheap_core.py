"""Cheap-premium days test (PREREG.md). Past data only, no orders.
daily[day] = {"move": {E: |index 14:29 - index E-1|}, "s": {E: index at E-1}, "d": index at 09:15 or None,
              "ce": {E: (minute, open, close)}, "pe": {E: ...}}  (ce/pe = at-the-money strike chosen from s[E])."""
import numpy as np

ENTRIES = [560, 630]
CUTS = [0.25, 0.33]
EXITS = [None, (20, 15), (30, 20), (50, 25)]
EOD = 870
SPEC = {"BANKNIFTY": 4 + 40 / 30, "NIFTY": 2 + 40 / 65, "SENSEX": 4 + 40 / 20}
VERSIONS = [(s, e, q, x) for s in ("straddle", "follow") for e in ENTRIES for q in range(len(CUTS)) for x in range(len(EXITS)) if not (s == "follow" and e != 630)]


def path(m, o, c, e):
    i = int(np.searchsorted(m, e))
    if i >= len(m) or m[i] != e or not o[i] > 0:
        return None
    return i


def run_exit(m, o, c, i, exit_rule):
    """(entry, exit) premiums. Exits at the close of the first minute that reaches target or stop."""
    entry = o[i]
    j = int(np.searchsorted(m, EOD))
    if exit_rule:
        tp, sl = exit_rule
        for k in range(i, min(j, len(m))):
            if c[k] >= entry * (1 + tp / 100) - 1e-9 or c[k] <= entry * (1 - sl / 100) + 1e-9:
                return entry, c[k]
    if j < len(m) and m[j] == EOD:
        return entry, o[j]
    if j > i and m[j - 1] >= EOD - 5:
        return entry, c[j - 1]
    return None


def combine(a, b):
    """Call + put on common minutes: (minute, open, close)."""
    common, ia, ib = np.intersect1d(a[0], b[0], return_indices=True)
    return common, a[1][ia] + b[1][ib], a[2][ia] + b[2][ib]


def net(ul, struct, series, e, x):
    m, o, c = series
    i = path(m, o, c, e)
    if i is None:
        return np.nan
    r = run_exit(m, o, c, i, EXITS[x])
    if r is None:
        return np.nan
    legs = 2 if struct == "straddle" else 1
    return r[1] - r[0] - legs * SPEC[ul] - 0.0015 * r[1]


def prepare(days, daily):
    """Per entry: ratio r[day], cheap thresholds, using earlier days only."""
    out = {}
    for e in ENTRIES:
        n = len(days)
        S = np.full(n, np.nan)
        M = np.full(n, np.nan)
        for k, d in enumerate(days):
            x = daily.get(d, {})
            ce, pe = x.get("ce", {}).get(e), x.get("pe", {}).get(e)
            if ce is not None and pe is not None and e in x.get("move", {}):
                i, j = path(*ce[:1], ce[1], ce[2], e), path(pe[0], pe[1], pe[2], e)
                if i is not None and j is not None:
                    S[k] = ce[1][i] + pe[1][j]
                    M[k] = x["move"][e]
        r = np.full(n, np.nan)
        for k in range(n):
            past = M[max(0, k - 10):k]
            if k >= 10 and not np.isnan(past).any() and len(past) == 10 and past.mean() > 0 and not np.isnan(S[k]):
                r[k] = S[k] / past.mean()
        thr = {q: np.full(n, np.nan) for q in range(len(CUTS))}
        for k in range(n):
            hist = r[max(0, k - 250):k]
            hist = hist[~np.isnan(hist)]
            if len(hist) >= 60:
                for q, cut in enumerate(CUTS):
                    thr[q][k] = np.quantile(hist, cut)
        out[e] = {"r": r, "thr": thr}
    return out


def stats(v):
    v = v[~np.isnan(v)]
    if len(v) < 2 or v.std(ddof=1) == 0:
        return len(v), float(v.mean()) if len(v) else 0.0, 0.0
    return len(v), float(v.mean()), float(v.mean() / (v.std(ddof=1) / np.sqrt(len(v))))


def study(ul, days, daily, split="2024-09-02", last="2026-11-09", runs=20):
    prep = prepare(days, daily)
    nets = {}
    for (s, e, q, x) in VERSIONS:
        if (s, e, x) in nets:
            continue
        a = np.full(len(days), np.nan)
        for k, d in enumerate(days):
            row = daily.get(d, {})
            if e not in row.get("ce", {}) or e not in row.get("pe", {}):
                continue
            if s == "straddle":
                a[k] = net(ul, s, combine(row["ce"][e], row["pe"][e]), e, x)
            elif row.get("d") is not None:
                side = "ce" if row["s"][e] > row["d"] else "pe"
                a[k] = net(ul, s, row[side][e], e, x)
        nets[(s, e, x)] = a
    early = np.array([d < split for d in days])
    inmain = np.array([d <= last for d in days])
    rng = np.random.default_rng(20261209)
    rows = []
    for (s, e, q, x) in VERSIONS:
        r, thr = prep[e]["r"], prep[e]["thr"][q]
        elig = ~np.isnan(thr) & ~np.isnan(r) & inmain
        cheap = elig & (r <= thr)
        a = nets[(s, e, x)]
        A, B = stats(a[cheap & early]), stats(a[cheap & ~early])
        rows.append({"v": (s, e, q, x), "A": A, "B": B, "both": A[0] >= 30 and B[0] >= 30 and A[1] > 0 and B[1] > 0,
                     "passed": A[0] >= 30 and B[0] >= 30 and A[1] > 0 and B[1] > 0 and A[2] >= 2 and B[2] >= 2,
                     "elig": elig, "cheap": cheap})
    luck = []
    for _ in range(runs):
        n = 0
        for rw in rows:
            s, e, q, x = rw["v"]
            a = nets[(s, e, x)]
            pool = np.flatnonzero(rw["elig"])
            if len(pool) < 30:
                continue
            pick = np.zeros(len(days), bool)
            pick[rng.choice(pool, size=min(int(rw["cheap"].sum()), len(pool)), replace=False)] = True
            A, B = stats(a[pick & early]), stats(a[pick & ~early])
            n += A[0] >= 30 and B[0] >= 30 and A[1] > 0 and B[1] > 0 and A[2] >= 2 and B[2] >= 2
        luck.append(int(n))

    def describe(rw):
        s, e, q, x = rw["v"]
        a = nets[(s, e, x)]
        res = {"structure": s, "entry": f"{e // 60:02d}:{e % 60:02d}", "cheapest": f"{int(CUTS[q] * 100)}%",
               "exit": "hold to 14:30" if EXITS[x] is None else f"+{EXITS[x][0]}% / -{EXITS[x][1]}%"}
        for key, mask in (("check", rw["cheap"] & ~early), ("choose", rw["cheap"] & early), ("not_cheap_check", rw["elig"] & ~rw["cheap"] & ~early),
                          ("not_cheap_choose", rw["elig"] & ~rw["cheap"] & early)):
            v = a[mask]
            v = v[~np.isnan(v)]
            d = {"trades": int(len(v))}
            if len(v):
                p = np.concatenate([[0], np.cumsum(v)])
                run = longest = 0
                for t in v:
                    run = run + 1 if t <= 0 else 0
                    longest = max(longest, run)
                d.update(worst=round(float(v.min()), 1), worst_fall=round(float((np.maximum.accumulate(p) - p).max())), losing_run=longest,
                         won_pct=round(100 * float((v > 0).mean())), avg=round(float(v.mean()), 1), total=round(float(v.sum())))
            res[key] = d
        return res

    passed = [rw for rw in rows if rw["passed"]]
    good = [rw for rw in rows if rw["both"]]
    show = passed + sorted([rw for rw in rows if rw not in passed and rw["A"][0] >= 30 and rw["B"][0] >= 30], key=lambda rw: -(rw["A"][1] + rw["B"][1]))[:5]
    typical = [(rw["A"][1] + rw["B"][1]) / 2 for rw in rows if rw["A"][0] >= 30 and rw["B"][0] >= 30]
    cheap_days = {f"{e // 60:02d}:{e % 60:02d}/{int(CUTS[q] * 100)}%": int(sum(rw["cheap"].sum() for rw in rows if rw["v"][1] == e and rw["v"][2] == q and rw["v"][0] == "straddle" and rw["v"][3] == 0)) for e in ENTRIES for q in range(2)}
    return {"index": ul, "versions": len(rows), "passed": len(passed), "profit_in_both": len(good), "coin_toss_passed": luck,
            "median_version_avg_pts": round(float(np.median(typical)), 1) if typical else None, "cheap_days": cheap_days,
            "cases": [dict(describe(rw), passed=rw["passed"], t=[round(rw["A"][2], 1), round(rw["B"][2], 1)]) for rw in show]}
