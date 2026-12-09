"""Winner anatomy (PREREG.md). Past data only, no orders. Needs cheap_core.py beside it.
daily[day] = {"open","hi","lo","close": full-day index values, "e": {E: {"s","hi","lo": index up to E-1, "ce","pe": (minute, open, close) from E}}}"""
import itertools

import numpy as np

import cheap_core as c

ENT = [560, 630, 720]
EXITS = [2, 3]                       # cheap_core.EXITS indexes: +30/-20, +50/-25
MODES = ["follow_move", "fade_move", "follow_gap", "fade_gap", "call", "put"]
FEATS = ["gap", "prev_range", "ret5", "move", "range_ratio", "pos", "close_pos", "weekday"]
CONT = [0, 1, 2, 3, 4, 6]            # continuous features (three-way cut); 5 = state, 7 = weekday
SPLIT, LAST = "2024-09-02", "2026-11-09"


def winner(series, e):
    m, o, cl = series
    i = c.path(m, o, cl, e)
    if i is None:
        return np.nan
    j = int(np.searchsorted(m, c.EOD))
    return float((cl[i:j] >= o[i] * 1.5 - 1e-9).any())


def samples(ul, days, daily, weekdays):
    """{E: dict of arrays} for one index. Needs 10 earlier days with data."""
    out = {e: {"f": [], "net": [], "win": [], "day": []} for e in ENT}
    ok = [k for k, d in enumerate(days) if d in daily and "close" in daily[d]]
    pos_in_ok = {k: i for i, k in enumerate(ok)}
    for k in ok:
        i = pos_in_ok[k]
        if i < 10:
            continue
        prev = daily[days[ok[i - 1]]]
        last10 = [daily[days[j]] for j in ok[i - 10:i]]
        avg_range = np.mean([(x["hi"] - x["lo"]) / x["close"] for x in last10])
        today = daily[days[k]]
        for e in ENT:
            x = today.get("e", {}).get(e)
            if not x or "ce" not in x or "pe" not in x:
                continue
            rows = []
            for side in ("ce", "pe"):
                series = x[side]
                rows.append([c.net(ul, "follow", series, e, xi) for xi in EXITS] + [winner(series, e)])
            f = [today["open"] / prev["close"] - 1, (prev["hi"] - prev["lo"]) / prev["close"], prev["close"] / daily[days[ok[i - 5]]]["close"] - 1,
                 x["s"] / today["open"] - 1, ((x["hi"] - x["lo"]) / today["open"]) / avg_range,
                 1.0 if x["s"] > prev["hi"] else (-1.0 if x["s"] < prev["lo"] else 0.0),
                 (prev["close"] - prev["lo"]) / max(prev["hi"] - prev["lo"], 1e-9), float(weekdays[k])]
            out[e]["f"].append(f)
            out[e]["net"].append([rows[0][:2], rows[1][:2]])      # [call, put] x exit
            out[e]["win"].append([rows[0][2], rows[1][2]])
            out[e]["day"].append(k)
    return {e: {k: np.array(v, float) for k, v in d.items()} for e, d in out.items()}


def side_of(mode, f):
    """+1 call / -1 put / 0 no trade, per sample."""
    gap, move = f[:, 0], f[:, 3]
    return {"follow_move": np.sign(move), "fade_move": -np.sign(move), "follow_gap": np.sign(gap), "fade_gap": -np.sign(gap),
            "call": np.ones(len(f)), "put": -np.ones(len(f))}[mode]


def outcome(d, mode, xi):
    s = side_of(mode, d["f"])
    n = np.where(s > 0, d["net"][:, 0, xi], np.where(s < 0, d["net"][:, 1, xi], np.nan))
    return n


def conditions(f, cuts):
    """{name: boolean mask}, cut-offs from the choose period."""
    out = {}
    for j in CONT:
        lo, hi = cuts[j]
        out[f"{FEATS[j]} low"], out[f"{FEATS[j]} high"] = f[:, j] <= lo, f[:, j] >= hi
    for v, nm in ((1, "above prev high"), (-1, "below prev low"), (0, "inside prev range")):
        out[nm] = f[:, 5] == v
    for w in range(5):
        out[f"weekday {w}"] = f[:, 7] == w
    return out


def tstat(v):
    v = v[~np.isnan(v)]
    if len(v) < 2 or v.std(ddof=1) == 0:
        return len(v), float(v.mean()) if len(v) else 0.0, 0.0
    return len(v), float(v.mean()), float(v.mean() / (v.std(ddof=1) / np.sqrt(len(v))))



def search(choose, runs_null=0, rng=None):
    """choose = {E: (pooled dict, index id array)}. Returns list of candidates sorted by t. Optionally shuffled outcomes."""
    cands = []
    for e, (d, _) in choose.items():
        f = d["f"]
        cuts = {j: (np.quantile(f[:, j], 1 / 3), np.quantile(f[:, j], 2 / 3)) for j in CONT}
        conds = conditions(f, cuts)
        names = list(conds)
        rules = [(a,) for a in names] + list(itertools.combinations(names, 2))
        masks = {r: np.logical_and.reduce([conds[x] for x in r]) for r in rules}
        for mode in MODES:
            for xi in range(len(EXITS)):
                y = outcome(d, mode, xi)
                if rng is not None:
                    y = y[rng.permutation(len(y))]
                valid = ~np.isnan(y)
                for r, m in masks.items():
                    sel = m & valid
                    if sel.sum() < 100:
                        continue
                    n, mean, t = tstat(y[sel])
                    cands.append((t, mean, n, e, mode, xi, r, cuts))
    cands.sort(key=lambda x: -x[0])
    return cands



def run(parts, days_by_index, runs=20):
    """parts = {index: samples(...) over ALL days}. Splits by date, searches the choose period, freezes top 3, checks once."""
    def make(early):
        out = {}
        for e in ENT:
            ds = {u: np.array(days_by_index[u]) for u in parts}
            keep = {u: ((ds[u][parts[u][e]["day"].astype(int)] < SPLIT) == early) & (ds[u][parts[u][e]["day"].astype(int)] <= LAST) for u in parts}
            d = {k: np.concatenate([parts[u][e][k][keep[u]] for u in parts]) for k in ("f", "net", "win", "day")}
            idx = np.concatenate([np.full(int(keep[u].sum()), i) for i, u in enumerate(parts)])
            out[e] = (d, idx)
        return out

    choose, check = make(True), make(False)
    cands = search(choose)
    rng = np.random.default_rng(20261209)
    null_best = [search(choose, rng=rng)[0][0] if True else 0 for _ in range(runs)]
    # anatomy: winner profile per feature, choose vs check
    anatomy = {}
    for e in ENT:
        rows = {}
        for name, per in (("choose", choose), ("check", check)):
            d, _ = per[e]
            win = d["win"].reshape(-1)
            f = np.repeat(d["f"], 2, axis=0)
            ok = ~np.isnan(win)
            share = float(win[ok].mean()) if ok.any() else None
            diffs = {}
            for j, fn in enumerate(FEATS):
                col = f[ok, j]
                diffs[fn] = round(float((col[win[ok] == 1].mean() - col.mean()) / (col.std() or 1)), 2) if (win[ok] == 1).any() else None
            rows[name] = {"samples": int(ok.sum()), "winner_share": None if share is None else round(100 * share, 1), "feature_gap_sd": diffs}
        anatomy[f"{e // 60:02d}:{e % 60:02d}"] = rows
    top, seen = [], set()
    for cd in cands:
        key = (cd[3], cd[4], cd[5], cd[6])
        if key not in seen:
            seen.add(key)
            top.append(cd)
        if len(top) == 3:
            break
    results = []
    for cd in top:
        t, mean, n, e, mode, xi, rule, cuts = cd
        got = {}
        for u in parts:
            ds = np.array(days_by_index[u])
            d = parts[u][e]
            day_ok = ds[d["day"].astype(int)]
            keepc = (day_ok >= SPLIT) & (day_ok <= LAST)
            sub = {k: d[k][keepc] for k in ("f", "net", "win", "day")}
            conds = conditions(sub["f"], cuts)
            m = np.logical_and.reduce([conds[x] for x in rule])
            y = outcome(sub, mode, xi)
            base = y[~np.isnan(y)]
            got[u] = (y[m & ~np.isnan(y)], base)
        allr = np.concatenate([v[0] for v in got.values()])
        allb = np.concatenate([v[1] for v in got.values()])
        N, M, T = tstat(allr)
        per = {}
        for u, (r, b) in got.items():
            nn, mm, tt = tstat(r)
            path = np.concatenate([[0], np.cumsum(r)]) if len(r) else np.array([0.0])
            run_ = longest = 0
            for q in r:
                run_ = run_ + 1 if q <= 0 else 0
                longest = max(longest, run_)
            per[u] = {"trades": nn, "avg": round(mm, 1), "worst": round(float(r.min()), 1) if len(r) else None,
                      "worst_fall": round(float((np.maximum.accumulate(path) - path).max())), "losing_run": longest, "no_rule_avg": round(float(b.mean()), 1) if len(b) else None}
        passed = N >= 100 and M > 0 and T >= 2 and sum(1 for v in per.values() if v["trades"] and v["avg"] > 0) >= 2
        results.append({"entry": f"{e // 60:02d}:{e % 60:02d}", "side": mode, "exit": "+30%/-20%" if xi == 0 else "+50%/-25%", "rule": " AND ".join(rule),
                        "choose": {"trades": n, "avg": round(mean, 1), "t": round(t, 1)}, "check": {"trades": N, "avg": round(M, 1), "t": round(T, 1)}, "per_index": per, "passed": bool(passed)})
    return {"candidates": len(cands), "searched_note": "rules with 100+ pooled trades", "passed": sum(r["passed"] for r in results), "top3": results,
            "best_choose_t_real": round(cands[0][0], 1) if cands else None, "best_choose_t_shuffled": [round(x, 1) for x in null_best], "anatomy": anatomy}
