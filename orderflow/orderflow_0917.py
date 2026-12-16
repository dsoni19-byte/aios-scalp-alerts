"""09:17 opening order-flow setup (BANKNIFTY futures). One-off, manual. Rules fixed before the first run. Never places orders.
Result goes ONLY to the owner's private Telegram; the public log shows counts only. Buy/sell split is the recorder's approximation."""
import os, sys
import pandas as pd
from orderflow_study import LOCAL, SYM, load_days, send

THRESH, MIN_RISK, MAX_RISK, COST = 0.10, 30.0, 200.0, 10.0
MINUTES = [f"09:{m:02d}" for m in range(15, 30)]
START = os.environ.get("START_DAY", "2026-12-07")

def setup(df):
    if "09:15" not in df.index or "09:16" not in df.index: return "excluded: opening minutes missing"
    f = df.loc[["09:15", "09:16"]]
    buy, sell = float(f["buy_vol"].sum()), float(f["sell_vol"].sum())
    if buy + sell <= 0: return "excluded: no classified volume"
    imb = (buy - sell) / (buy + sell); o, c = float(f["open"].iloc[0]), float(f["close"].iloc[1])
    side = 1 if imb >= THRESH and c > o else (-1 if imb <= -THRESH and c < o else 0)
    info = f"imbalance {imb:+.2f}, price {o:.0f}->{c:.0f}"
    if not side: return f"no trade ({info})"
    if "09:17" not in df.index: return "excluded: 09:17 missing"
    entry = float(df.loc["09:17", "open"]); stop = float(f["low"].min() if side == 1 else f["high"].max())
    risk = (entry - stop) * side
    if not MIN_RISK <= risk <= MAX_RISK: return f"no trade (stop distance {risk:.0f}; {info})"
    target = entry + 2 * risk * side
    for m in MINUTES[2:]:
        if m not in df.index: return f"excluded: minute {m} missing"
        r = df.loc[m]
        hit_stop = r["low"] <= stop if side == 1 else r["high"] >= stop
        hit_tgt = r["high"] >= target if side == 1 else r["low"] <= target
        if hit_stop or hit_tgt:
            px, why = (stop, "STOP") if hit_stop else (target, "TARGET"); break
    else:
        px, why, m = float(df.loc["09:29", "close"]), "TIME", "09:29"
    pts = (px - entry) * side
    return f"{'BUY' if side == 1 else 'SELL'} {entry:.1f} stop {stop:.1f} target {target:.1f} -> {why} at {m}: gross {pts:+.0f}, net {pts - COST:+.0f} ({info})"

def main():
    raw, problems = load_days()
    lines, pts = [], []
    for d, df in sorted(raw.items()):
        if d < START:
            continue
        df = df[df.symbol == SYM].copy()
        df["m"] = df.minute_ist.astype(str).str[-5:]
        res = setup(df.drop_duplicates("m").set_index("m"))
        lines.append(f"{d[5:]}: {res}")
        if "net " in res:
            pts.append(float(res.split("net ")[1].split()[0]))
    lines += [f"{d[5:]}: excluded: {why}" for d, why in problems if d >= START]
    excluded = sum("excluded" in x for x in lines)
    text = (f"9:17 order-flow setup, days from {START} (paper, BANKNIFTY futures, 1:2, cost 10 pts)\n"
            f"LOSS FIRST: worst {min(pts, default=0):+.0f}, losing trades {sum(p < 0 for p in pts)} of {len(pts)}\n"
            f"Total net {sum(pts):+.0f} pts | days {len(lines)}, excluded {excluded}\n" + "\n".join(lines)
            + "\nToo few trades to judge. Buy/sell split is an estimate.")
    print(f"days {len(lines)}, trades {len(pts)}, excluded {excluded}")
    return send(text)


if __name__ == "__main__":
    sys.exit(0 if main() or LOCAL else 1)
