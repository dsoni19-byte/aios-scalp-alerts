"""Hilega Milega on the bought option's own chart (PREREG.md). Past data only, no orders. Needs hm_core.py beside it."""
import numpy as np

import hm_core as h

TFS = [3, 5]
CONFIRMS = ["none", "vwap", "rsi50", "gap5", "vwap_rsi50", "all"]


def option_signals(series):
    """series: {'CE': (minute,o,hi,lo,c,vol), 'PE': ...} of one day. -> (minute, 'CE'|'PE') per (tf index, confirm index) or None."""
    out = {}
    for ti, tf in enumerate(TFS):
        best = {}
        for typ, (m, o, hi, lo, c, vol) in series.items():
            k = (m - h.OPEN) // tf
            ends, close, vw, cum = [], [], [], 0.0
            pv = np.cumsum(((hi + lo + c) / 3) * vol)
            vv = np.cumsum(vol)
            for kk in np.unique(k):
                idx = np.flatnonzero(k == kk)[-1]
                ends.append(h.OPEN + (kk + 1) * tf)
                close.append(c[idx])
                vw.append(pv[idx] / vv[idx] if vv[idx] > 0 else np.nan)
            close = np.array(close, float)
            ind = h.indicators(close)
            state, s, red = ind["state"], ind["rsi"], ind["red"]
            for i in range(1, len(state)):
                e = ends[i]
                if state[i] != 1 or state[i - 1] == 1 or not h.FIRST_ENTRY <= e <= h.LAST_ENTRY:
                    continue
                ok = {"none": True, "vwap": bool(close[i] > vw[i]), "rsi50": bool(s[i] > 50), "gap5": bool(s[i] - red[i] >= 5)}
                ok["vwap_rsi50"] = ok["vwap"] and ok["rsi50"]
                ok["all"] = ok["vwap"] and ok["rsi50"] and ok["gap5"]
                for ci, name in enumerate(CONFIRMS):
                    if ok[name] and ((ti, ci) not in best or e < best[(ti, ci)][0]):
                        best[(ti, ci)] = (e, typ)
        out.update(best)
    return out


def trades(days, daily):
    """daily[day] = {'CE': arrays, 'PE': arrays}. Returns signals{key:{day_no:(m,typ)}}, net{key: array[day, fired/other, exit]}."""
    sig = {}
    for n, day in enumerate(days):
        if "CE" in daily.get(day, {}) and "PE" in daily[day]:
            for key, v in option_signals(daily[day]).items():
                sig.setdefault(key, {})[n] = v
    net = {}
    for key, per_day in sig.items():
        a = np.full((len(days), 2, len(h.EXITS)), np.nan, np.float32)
        for n, (m, typ) in per_day.items():
            for slot, t in enumerate((typ, "PE" if typ == "CE" else "CE")):
                s = daily[days[n]][t]
                for x, ex in enumerate(h.EXITS):
                    r = h.simulate(s[0], s[1], s[2], s[3], s[4], m, *ex)
                    if r is None:
                        break
                    a[n, slot, x] = r[1] - r[0] - h.SPEC[daily["_ul"]][1] - 0.0015 * r[1]
        net[key] = a
    return sig, net


def study(ul, days, daily, first="2024-09-02", last="2026-11-09"):
    daily["_ul"] = ul
    sig, net = trades(days, daily)
    main = np.array([first <= d <= last for d in days])
    old = np.array([d < first for d in days])
    early = np.array([d < "2026-01-01" for d in days])
    rows = []
    for key in sorted(net):
        for x in range(len(h.EXITS)):
            v = net[key][:, 0, x]
            a, b = h.stats(v[main & early]), h.stats(v[main & ~early])
            both = a[0] >= 30 and b[0] >= 30 and a[1] > 0 and b[1] > 0
            rows.append({"key": key, "x": x, "early": a, "later": b, "both": both, "passed": both and a[2] >= 2 and b[2] >= 2})

    def describe(key, x, mask):
        v = net[key][mask, 0, x]
        v = v[~np.isnan(v)].astype(float)
        kind, tg, st = h.EXITS[x]
        u = "%" if kind == "pct" else " pts"
        d = {"chart": f"{TFS[key[0]]} min", "confirm": CONFIRMS[key[1]], "target": f"+{tg}{u}", "stop": f"-{st}{u}", "trades": len(v)}
        if len(v):
            path = np.concatenate([[0], np.cumsum(v)])
            run = longest = 0
            for p in v:
                run = run + 1 if p <= 0 else 0
                longest = max(longest, run)
            d.update(worst_pts=round(float(v.min())), worst_fall_pts=round(float((np.maximum.accumulate(path) - path).max())), longest_losing_run=longest,
                     profit_trades_pct=round(100 * float((v > 0).mean())), avg_pts=round(float(v.mean()), 1), total_pts=round(float(v.sum())))
        return d

    passed = [r for r in rows if r["passed"]]
    strongest = sorted((r for r in rows if r["both"]), key=lambda r: -min(r["early"][2], r["later"][2]))[:5]
    if not strongest:
        strongest = sorted((r for r in rows if r["early"][0] >= 30 and r["later"][0] >= 30), key=lambda r: -(r["early"][1] + r["later"][1]))[:5]
    picks = {(r["key"], r["x"]): r for r in passed + strongest}
    other = [h.stats(net[r["key"]][main, 1, r["x"]])[1] for r in rows if h.stats(net[r["key"]][main, 1, r["x"]])[0] >= 30]
    own = [(r["early"][1] + r["later"][1]) / 2 for r in rows if r["early"][0] >= 30 and r["later"][0] >= 30]
    return {"index": ul, "from": first, "to": last, "days": int(main.sum()), "older_days": int(old.sum()), "versions": len(rows), "passed": len(passed),
            "profit_in_both": sum(r["both"] for r in rows), "signal_days": {f"{TFS[k[0]]}min/{CONFIRMS[k[1]]}": int(sum(1 for n in s if main[n])) for k, s in sig.items()},
            "median_version_avg_pts": round(float(np.median(own)), 1) if own else None, "median_other_option_avg_pts": round(float(np.median(other)), 1) if other else None,
            "cases": [{"passed": r["passed"], "t": [round(r["early"][2], 1), round(r["later"][2], 1)], "main": describe(k, x, main), "older": describe(k, x, old)} for (k, x), r in picks.items()]}
