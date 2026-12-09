"""Expiry-day tickets (PREREG.md). Past data only, no orders.
daily[day] = {"open": index 09:15 value, "s0920": ATM straddle open at 09:20 or None, "e": {E: {"s": index at E-1, "tk": {(side, dist): (minute, open, close)}}}}"""
import datetime as dt

import numpy as np

ENT = [750, 810]
DIST = [0.005, 0.01, 0.015]
EXIT_TIMES = [870, 915]
TARGETS = [None, 100, 300]
STRUCTS = ["follow", "fade", "both"]
MIN_PREMIUM = 5.0
SPEC = {"BANKNIFTY": 4 + 40 / 30, "NIFTY": 2 + 40 / 65, "SENSEX": 4 + 40 / 20}
SPLIT, LAST = "2024-09-02", "2026-11-09"
VERSIONS = [(e, d, s, x, t) for e in ENT for d in DIST for s in STRUCTS for x in EXIT_TIMES for t in TARGETS]


def leg(series, e, target, exit_min, fixed):
    """Net points of one ticket or nan. Exits at the close of the first minute reaching the target; else sold at exit_min."""
    m, o, c = series
    i = int(np.searchsorted(m, e))
    if i >= len(m) or m[i] != e or o[i] < MIN_PREMIUM:
        return np.nan
    entry = o[i]
    j = int(np.searchsorted(m, exit_min))
    px = None
    if target is not None:
        hit = np.flatnonzero(c[i:j] >= entry * (1 + target / 100) - 1e-9)
        if hit.size:
            px = c[i + hit[0]]
    if px is None:
        if j < len(m) and m[j] == exit_min:
            px = o[j]
        elif j > i and m[j - 1] >= exit_min - 5:
            px = c[j - 1]
        else:
            return np.nan
    return px - entry - fixed - 0.0015 * px


def version_net(ul, row, v):
    e, d, s, x, t = v
    ent = row.get("e", {}).get(e)
    if not ent:
        return np.nan
    fixed = SPEC[ul]
    call, put = ent["tk"].get(("ce", d)), ent["tk"].get(("pe", d))
    if call is None or put is None:
        return np.nan
    if s == "both":
        a, b = leg(call, e, t, x, fixed), leg(put, e, t, x, fixed)
        return a + b
    move = ent["s"] - row["open"]
    if move == 0:
        return np.nan
    up = move > 0 if s == "follow" else move < 0
    return leg(call if up else put, e, t, x, fixed)


def detect_expiries(days, daily):
    """Indices of expiry days from the 09:20 straddle (see PREREG.md)."""
    S = [daily.get(d, {}).get("s0920") for d in days]
    out = []
    for k in range(1, len(days) - 1):
        if S[k] and S[k - 1] and S[k + 1] and S[k] <= 0.8 * S[k - 1] and S[k + 1] >= 1.25 * S[k]:
            gap = (dt.date.fromisoformat(days[k + 1]) - dt.date.fromisoformat(days[k - 1])).days
            if gap <= 7:
                out.append(k)
    return out


def rule_day(ul, day):
    d = dt.date.fromisoformat(day)
    if ul == "NIFTY":
        return d.weekday() == 1
    if ul == "SENSEX":
        return d.weekday() == 3
    return d.weekday() == 1 and (d + dt.timedelta(days=7)).month != d.month


def stats(v):
    v = v[~np.isnan(v)]
    if len(v) < 2 or v.std(ddof=1) == 0:
        return len(v), float(v.mean()) if len(v) else 0.0, 0.0
    return len(v), float(v.mean()), float(v.mean() / (v.std(ddof=1) / np.sqrt(len(v))))


def ex_best3(v):
    v = np.sort(v[~np.isnan(v)])
    return float(v[:-3].mean()) if len(v) > 3 else float("nan")


def describe(v):
    v = v[~np.isnan(v)].astype(float)
    d = {"trades": int(len(v))}
    if len(v):
        p = np.concatenate([[0], np.cumsum(v)])
        run = longest = 0
        for q in v:
            run = run + 1 if q <= 0 else 0
            longest = max(longest, run)
        top3 = np.sort(v)[-3:].sum()
        d.update(worst=round(float(v.min()), 1), worst_fall=round(float((np.maximum.accumulate(p) - p).max())), losing_run=longest, won_pct=round(100 * float((v > 0).mean())),
                 avg=round(float(v.mean()), 1), total=round(float(v.sum())), avg_ex_best3=None if len(v) <= 3 else round(ex_best3(v), 1),
                 best3_share_pct=None if v.sum() <= 0 else round(100 * float(top3 / v.sum())))
    return d


def study(ul, days, daily):
    exp = detect_expiries(days, daily)
    exp_set = set(exp)
    late = [k for k in exp if days[k] >= "2025-09-01"]
    rule_days = [k for k, d in enumerate(days) if d >= "2025-09-01" and rule_day(ul, d) and d <= LAST]
    calendar = {"found": len(exp), "found_since_2025_09": len(late),
                "share_on_rule_weekday": round(100 * sum(rule_day(ul, days[k]) for k in late) / max(len(late), 1)),
                "rule_days_found_pct": round(100 * len(set(late) & set(rule_days)) / max(len(rule_days), 1)),
                "weekday_counts": {str(w): int(sum(dt.date.fromisoformat(days[k]).weekday() == w for k in exp)) for w in range(5)}}
    in_main = np.array([d <= LAST for d in days])
    early = np.array([d < SPLIT for d in days])
    is_exp = np.array([k in exp_set for k in range(len(days))])
    rows = []
    for v in VERSIONS:
        a = np.array([version_net(ul, daily[d], v) if daily.get(d) else np.nan for d in days])
        A, B = stats(a[is_exp & in_main & early]), stats(a[is_exp & in_main & ~early])
        e3A, e3B = ex_best3(a[is_exp & in_main & early]), ex_best3(a[is_exp & in_main & ~early])
        both = A[0] >= 30 and B[0] >= 30 and A[1] > 0 and B[1] > 0
        passed = both and A[2] >= 2 and B[2] >= 2 and e3A > 0 and e3B > 0
        rows.append({"v": v, "A": A, "B": B, "both": both, "passed": passed, "a": a})
    ok = [r for r in rows if r["A"][0] >= 30 and r["B"][0] >= 30]
    best = sorted(ok, key=lambda r: -(r["A"][1] + r["B"][1]))[:5]
    passed = [r for r in rows if r["passed"]]
    show = passed + [r for r in best if r not in passed]

    def label(v):
        e, d, s, x, t = v
        return {"entry": f"{e // 60:02d}:{e % 60:02d}", "otm": f"{d * 100:.1f}%", "structure": s, "sell_at": f"{x // 60:02d}:{x % 60:02d}", "target": "hold" if t is None else f"+{t}%"}
    cases = []
    for r in show:
        a = r["a"]
        cases.append(dict(label(r["v"]), passed=r["passed"], t=[round(r["A"][2], 1), round(r["B"][2], 1)],
                          choose=describe(a[is_exp & in_main & early]), check=describe(a[is_exp & in_main & ~early]),
                          non_expiry_check=describe(a[~is_exp & in_main & ~early]).get("avg")))
    typical = [(r["A"][1] + r["B"][1]) / 2 for r in ok]
    return {"index": ul, "calendar": calendar, "valid": bool(calendar["share_on_rule_weekday"] >= 90 and calendar["rule_days_found_pct"] >= 90),
            "versions": len(rows), "passed": len(passed), "profit_in_both": sum(r["both"] for r in rows), "versions_with_enough_trades": len(ok),
            "median_version_avg_pts": round(float(np.median(typical)), 1) if typical else None, "cases": cases}
