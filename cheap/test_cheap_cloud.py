"""Store file -> core -> message on made-up data. Run: python test_cheap_cloud.py"""
import datetime as dt
import sys
from collections import defaultdict
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import numpy as np
import cheap_cloud as cc
import cheap_core as c

IST, rng = cc.IST, np.random.default_rng(4)
days = [d.isoformat() for d in (dt.date(2022, 1, 3) + dt.timedelta(days=i) for i in range(1100)) if d.weekday() < 5]
series = {f"{s}|{o}": {k: [] for k in ("timestamp", "open", "close", "strike", "spot")} for s in ("ce", "pe") for o in range(-2, 3)}
for n, day in enumerate(days):
    y, mo, d = map(int, day.split("-"))
    px = 50000 + rng.normal(0, 100)
    for k in range(376):
        m = 555 + k
        t = dt.datetime(y, mo, d, m // 60, m % 60, tzinfo=IST).timestamp()
        for key, ser in series.items():
            off = int(key.split("|")[1])
            prem = 200 + rng.normal(0, 3)
            for name, v in zip(ser, (t, prem, prem, (round(px / 100) + off) * 100, px + k)):
                ser[name].append(v)
daily = defaultdict(dict)
cc.add_chunk({"series": series}, "BANKNIFTY", daily)
x = daily[days[0]]
assert abs((x["s"][630] - x["d"]) - 74) < 1e-6 and abs((x["s"][560] - x["d"]) - 4) < 1e-6          # index of minute E-1 minus 09:15 value
assert set(x["ce"]) == {560, 630} and x["ce"][560][0][0] == 560 and x["ce"][630][0][-1] == c.EOD     # starts at entry, nothing after 14:30
assert abs(x["move"][560] - 310) < 1e-6 and abs(x["move"][630] - 240) < 1e-6                          # 14:29 minus E-1
r = c.study("BANKNIFTY", sorted(daily), daily, runs=2)
r["days_in_store"] = len(daily)
text = cc.message({"BANKNIFTY": r})
assert r["versions"] == 24 and "BANKNIFTY" in text and len(text) <= 4000, text[:300]
print("cheap cloud tests passed")
