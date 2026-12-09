"""Store file -> core -> message on made-up data. Run: python test_hm2_cloud.py"""
import datetime as dt
import sys
from collections import defaultdict
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import numpy as np
import hm2_cloud as c
import hm_core as h

IST, rng = c.IST, np.random.default_rng(3)
days = [d.isoformat() for d in (dt.date(2024, 8, 1) + dt.timedelta(days=i) for i in range(700)) if d.weekday() < 5]
series = {f"{s}|{o}": {k: [] for k in ("timestamp", "open", "high", "low", "close", "volume", "strike", "spot")} for s in ("ce", "pe") for o in range(-3, 4)}
for n, day in enumerate(days):
    y, mo, d = map(int, day.split("-"))
    px = 50000 + n
    for k in range(376):
        m = 555 + k
        t = dt.datetime(y, mo, d, m // 60, m % 60, tzinfo=IST).timestamp()
        for key, ser in series.items():
            off = int(key.split("|")[1])
            prem = 200 + 30 * np.sin(k / 15 + n) + rng.normal(0, 2) + (off if key[:2] == "ce" else -off)
            for name, v in zip(ser, (t, prem, prem + 1, prem - 1, prem, 500.0, (round(px / 100) + off) * 100, px)):
                ser[name].append(v)
daily, count = defaultdict(dict), [0]
c.add_chunk({"series": series}, "BANKNIFTY", daily, count)
d0 = daily[days[0]]
assert set(d0) == {"CE", "PE"} and d0["CE"][0][0] == 555 and d0["CE"][0][-1] == h.EOD   # fixed strike, nothing after 14:30
assert len(d0["CE"]) == 6 and len(d0["CE"][5]) == len(d0["CE"][0])
import hm2_core as g
r = g.study("BANKNIFTY", sorted(daily), daily, first="2024-09-02", last="2026-11-09")
r["days_with_call_and_put"] = "x"
text = c.message({"BANKNIFTY": r})
assert r["versions"] > 0 and "BANKNIFTY" in text and len(text) <= 4000, text[:300]
print("hm2 cloud tests passed")
