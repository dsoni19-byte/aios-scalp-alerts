"""Premium-target exits, rules in PREREG.md. Past data only, read-only on all inputs.
Run: python -X utf8 research/scripts/premium_target_2026-12-08/premium_target.py"""
import csv
import datetime as dt
import json
import os
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[min(3, len(Path(__file__).resolve().parents) - 1)]
OUT = Path(__file__).resolve().parent
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
OPT_DIRS = ["research/pankaj_backtest_2026-11-15/rolling_cache", "research/pankaj_backtest_2026-11-15/rolling_cache_2"]
OH_DIR = "research/data/oh_option_minutes"
ENTRIES = [556, 560, 570, 600, 660, 720, 780, 840]
EOD = 870  # 14:30 (owner 2026-12-08: "check until 2:30 only")
TARGETS = [("pct", 10), ("pct", 20), ("pct", 30), ("pct", 50), ("pct", 100), ("pts", 20), ("pts", 40), ("pts", 60), ("pts", 100)]
STOPS = [10, 20, 30, 50, None]
EXITS = [(t, s) for t in TARGETS for s in STOPS]
STRIKES = [0, 200]
STEP = 100  # strike spacing
FIRST = "2024-09-02"
GROUPS = ["all", "gap_up", "gap_down", "flat"]


def hhmm(m):
    return f"{m // 60:02d}:{m % 60:02d}"


def cost(px):
    return 4.0 + 40.0 / 30.0 + 0.0015 * px


def simulate(minute, o, h, l, c, entry_m, target, stop):
    """One bought option. minute/o/h/l/c: arrays sorted by minute. Returns (entry, exit, exit_minute, how) or None.
    how: 'target' | 'stop' | 'eod'. Stop is checked before target inside one minute."""
    i = np.searchsorted(minute, entry_m)
    if i >= len(minute) or minute[i] != entry_m or not o[i] > 0:
        return None
    j = np.searchsorted(minute, EOD)
    entry = o[i]
    kind, val = target
    tp = entry * (1 + val / 100) if kind == "pct" else entry + val
    sp = entry * (1 - stop / 100) if stop else None
    hit_t = np.flatnonzero(h[i:j] >= tp - 1e-9)
    hit_s = np.flatnonzero(l[i:j] <= sp + 1e-9) if sp is not None else np.empty(0, int)
    t = hit_t[0] if hit_t.size else None
    s = hit_s[0] if hit_s.size else None
    if s is not None and (t is None or s <= t):
        k = i + s
        return entry, (min(o[k], sp) if k > i else sp), int(minute[k]), "stop"
    if t is not None:
        return entry, tp, int(minute[i + t]), "target"
    if j < len(minute) and minute[j] == EOD:
        return entry, o[j], EOD, "eod"
    if j > i and minute[j - 1] >= EOD - 5:
        return entry, c[j - 1], int(minute[j - 1]), "eod"
    return None


def option_index():
    index = {}
    for d in OPT_DIRS:
        for f in os.listdir(ROOT / d):
            parts = f[:-5].split("_")
            if len(parts) == 4 and parts[0] == parts[1]:
                index.setdefault(parts[0], {}).setdefault((parts[2], parts[3]), str(ROOT / d / f))
    for f in os.listdir(ROOT / OH_DIR):
        if f.endswith(".json"):
            day, typ, off = f[:-5].split("_")
            n = int(off)
            key = ("CE" if typ == "CALL" else "PE", "ATM" if n == 0 else f"ATM{'p' if n > 0 else 'm'}{abs(n)}")
            index.setdefault(day, {}).setdefault(key, str(ROOT / OH_DIR / f))
    return index


def load_book(day, files, wanted):
    """{(CE|PE, strike): (minute, o, h, l, c)} for the wanted strikes only."""
    book = {}
    for (typ, _), path in files.items():
        with open(path) as fh:
            x = json.load(fh)
        if isinstance(x, dict):
            r = x.get("rows", x)
            rows = zip(r["timestamp"], r["open"], r["high"], r["low"], r["close"], r["strike"])
        else:
            rows = x
        for t, o, h, l, c, k in rows:
            key = (typ, int(round(k)))
            if key in wanted:
                tm = dt.datetime.fromtimestamp(t, IST)
                if tm.date().isoformat() == day:
                    book.setdefault(key, {})[tm.hour * 60 + tm.minute] = (o, h, l, c)
    out = {}
    for key, bars in book.items():
        m = np.array(sorted(bars))
        a = np.array([bars[i] for i in m], float)
        out[key] = (m, a[:, 0], a[:, 1], a[:, 2], a[:, 3])
    return out


def index_open_at(day):
    for p in (ROOT / f"data/warehouse/index_candles/BANKNIFTY/{day}.csv", ROOT / f"research/data/scalp_longhist/BANKNIFTY/{day}.csv"):
        if p.exists():
            with open(p) as fh:
                return {int(r["ts"][11:13]) * 60 + int(r["ts"][14:16]): float(r["open"]) for r in csv.DictReader(fh)}
    return {}


def daily():
    with open(ROOT / "research/data/daily/BANKNIFTY_daily.json") as fh:
        j = json.load(fh)
    days = [dt.datetime.fromtimestamp(t, IST).date().isoformat() for t in j["timestamp"]]
    return {days[i]: (j["open"][i], (j["open"][i] - j["close"][i - 1]) / j["close"][i - 1]) for i in range(1, len(days))}


def build():
    """arrays: net points and percent [day, entry, CE/PE, strike, exit]; hit minute where the target was reached."""
    index, d1 = option_index(), daily()
    days = sorted(d for d in index if d in d1 and d >= FIRST)
    shape = (len(days), len(ENTRIES), 2, len(STRIKES), len(EXITS))
    pts = np.full(shape, np.nan, np.float32)
    pct = np.full(shape, np.nan, np.float32)
    hit = np.zeros(shape, np.int16)
    move = np.zeros((len(days), len(ENTRIES)), np.int8)
    gap = np.array([d1[d][1] for d in days])
    for n, day in enumerate(days):
        op = d1[day][0]
        atm = int(round(op / STEP)) * STEP
        wanted = {("CE", atm + s) for s in STRIKES} | {("PE", atm - s) for s in STRIKES}
        book = load_book(day, index[day], wanted)
        spot = index_open_at(day)
        for e, em in enumerate(ENTRIES):
            if em in spot:
                move[n, e] = np.sign(spot[em] - op)
            for ti, typ in enumerate(("CE", "PE")):
                for si, off in enumerate(STRIKES):
                    series = book.get((typ, atm + off if typ == "CE" else atm - off))
                    if series is None:
                        continue
                    for x, (target, stop) in enumerate(EXITS):
                        r = simulate(*series, em, target, stop)
                        if r is None:
                            break
                        entry, ex, m, how = r
                        net = ex - entry - cost(ex)
                        pts[n, e, ti, si, x] = net
                        pct[n, e, ti, si, x] = 100 * net / entry
                        if how == "target":
                            hit[n, e, ti, si, x] = m
        if n % 50 == 0:
            print("day", n, "of", len(days), flush=True)
    return days, gap, move, pts, pct, hit


def tstat(v):
    n = np.sum(~np.isnan(v), axis=0)
    mean = np.nanmean(v, axis=0)
    sd = np.nanstd(v, axis=0, ddof=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        return n, mean, mean / (sd / np.sqrt(n))


def search(days, gap, direction, pts):
    """direction [day, entry]: +1 call, -1 put, 0 no trade. Returns list of per-version dicts."""
    early = np.array([d < "2026-01-01" for d in days])
    masks = {"all": np.ones(len(days), bool), "gap_up": gap >= .002, "gap_down": gap <= -.002, "flat": np.abs(gap) < .002}
    rows = []
    for e in range(len(ENTRIES)):
        for rule, sign in (("follow", 1), ("fade", -1)):
            d = direction[:, e] * sign
            chosen = np.where((d == 1)[:, None, None], pts[:, e, 0], np.where((d == -1)[:, None, None], pts[:, e, 1], np.nan))
            for g in GROUPS:
                a = tstat(chosen[masks[g] & early])
                b = tstat(chosen[masks[g] & ~early])
                ok = (a[0] >= 30) & (a[1] > 0) & (a[2] >= 2) & (b[0] >= 30) & (b[1] > 0) & (b[2] >= 2)
                both = (a[0] >= 30) & (b[0] >= 30) & (a[1] > 0) & (b[1] > 0)
                for si in range(len(STRIKES)):
                    for x in range(len(EXITS)):
                        rows.append({"e": e, "rule": rule, "group": g, "si": si, "x": x, "passed": bool(ok[si, x]), "both": bool(both[si, x]),
                                     "early": (int(a[0][si, x]), float(a[1][si, x]), float(a[2][si, x])),
                                     "later": (int(b[0][si, x]), float(b[1][si, x]), float(b[2][si, x]))})
    return rows


def describe(row, days, gap, move, pts, pct, hit):
    e, si, x = row["e"], row["si"], row["x"]
    d = move[:, e] * (1 if row["rule"] == "follow" else -1)
    mask = {"all": np.ones(len(days), bool), "gap_up": gap >= .002, "gap_down": gap <= -.002, "flat": np.abs(gap) < .002}[row["group"]]
    idx = [n for n in range(len(days)) if mask[n] and d[n] and not np.isnan(pts[n, e, 0 if d[n] > 0 else 1, si, x])]
    p = np.array([pts[n, e, 0 if d[n] > 0 else 1, si, x] for n in idx])
    q = np.array([pct[n, e, 0 if d[n] > 0 else 1, si, x] for n in idx])
    h = np.array([hit[n, e, 0 if d[n] > 0 else 1, si, x] for n in idx])
    (kind, val), stop = EXITS[x]
    reached = h[h > 0]
    return {"entry": hhmm(ENTRIES[e]), "rule": row["rule"], "days": row["group"], "strike": ["ATM", f"{STRIKES[1]} out"][si],
            "target": f"+{val}{'%' if kind == 'pct' else ' pts'}", "stop": f"-{stop}%" if stop else "none",
            "trades": len(p), "target_reached_pct": round(100 * len(reached) / max(len(p), 1)),
            "profit_trades_pct": round(100 * float((p > 0).mean())), "avg_pts": round(float(p.mean()), 1), "avg_pct": round(float(q.mean()), 1),
            "total_pts": round(float(p.sum())), "worst_pts": round(float(p.min())), "worst_pct": round(float(q.min())),
            "t_early": round(row["early"][2], 1), "t_later": round(row["later"][2], 1),
            "target_time_median": hhmm(int(np.median(reached))) if len(reached) else None}


def analyse(days, gap, move, pts, pct, hit):
    assert hit.max() < EOD, "a target was counted at or after the close time"
    rows = search(days, gap, move, pts)
    rng = np.random.default_rng(20261208)
    luck_pass, luck_both = [], []
    for i in range(20):
        coin = rng.choice(np.array([-1, 1], np.int8), size=move.shape) * (move != 0)
        r = search(days, gap, coin, pts)
        luck_pass.append(sum(v["passed"] for v in r))
        luck_both.append(sum(v["both"] for v in r))
        print("coin toss run", i + 1, luck_pass[-1], flush=True)
    passed = [describe(r, days, gap, move, pts, pct, hit) for r in rows if r["passed"]]
    both = sorted((r for r in rows if r["both"]), key=lambda r: -min(r["early"][2], r["later"][2]))
    # when do targets get reached: ATM, follow, all days, no stop
    timing = []
    for e, em in enumerate(ENTRIES):
        for target in (("pct", 10), ("pct", 20), ("pct", 30), ("pct", 50)):
            x = EXITS.index((target, None))
            both_sides = hit[:, e, :, 0, x]
            valid = ~np.isnan(pts[:, e, :, 0, x])
            got = both_sides[both_sides > 0]
            timing.append({"entry": hhmm(em), "target": f"+{target[1]}%", "reached_pct_either_side": round(100 * len(got) / max(valid.sum(), 1)),
                           "median_time": hhmm(int(np.median(got))) if len(got) else None})
    priced = int((~np.isnan(pts[:, 0, 0, 0, 0])).sum())
    out = {"close_time": hhmm(EOD), "latest_target_hit": hhmm(int(hit.max())), "days": len(days), "from": days[0], "to": days[-1], "call_atm_priced_at_0916": priced, "versions": len(rows), "passed": len(passed),
           "profit_in_both_parts": len(both), "coin_toss_passed": luck_pass, "coin_toss_profit_in_both": luck_both,
           "passed_rows": passed, "best_in_both": [describe(r, days, gap, move, pts, pct, hit) for r in both[:25]], "timing": timing}
    return out


def main():
    out = analyse(*build())
    (OUT / "result.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in out.items() if k not in ("passed_rows", "best_in_both", "timing")}))


if __name__ == "__main__":
    main()
