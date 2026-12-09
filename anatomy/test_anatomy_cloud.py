"""Store file -> samples -> run -> message on made-up data. Run: python test_anatomy_cloud.py"""
import datetime as dt
import sys
from collections import defaultdict
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import numpy as np
import anatomy_cloud as ac
import anatomy_core as a
import cheap_core as c

IST, rng = ac.IST, np.random.default_rng(6)
days = [d.isoformat() for d in (dt.date(2022, 1, 3) + dt.timedelta(days=i) for i in range(1100)) if d.weekday() < 5]
series = {f"{s}|{o}": {k: [] for k in ("timestamp", "open", "close", "strike", "spot")} for s in ("ce", "pe") for o in range(-2, 3)}
for n, day in enumerate(days):
    y, mo, d = map(int, day.split("-"))
    px = 50000 + rng.normal(0, 150)
    for k in range(376):
        m = 555 + k
        t = dt.datetime(y, mo, d, m // 60, m % 60, tzinfo=IST).timestamp()
        for key, ser in series.items():
            off = int(key.split("|")[1])
            prem = 200 + rng.normal(0, 3)
            for name, v in zip(ser, (t, prem, prem, (round(px / 100) + off) * 100, px + k)):
                ser[name].append(v)
daily = defaultdict(dict)
ac.add_chunk({"series": series}, "BANKNIFTY", daily)
x = daily[days[0]]
assert x["e"][630]["ce"][0][0] == 630 and x["e"][630]["ce"][0][-1] == c.EOD and x["close"] - x["open"] == 374
assert x["e"][560]["hi"] - x["e"][560]["lo"] == 4                    # index up to minute 559 only: 555..559 minus first minute offset
days = sorted(daily)
parts = {"BANKNIFTY": a.samples("BANKNIFTY", days, daily, [dt.date.fromisoformat(d).weekday() for d in days])}
r = a.run(parts, {"BANKNIFTY": days}, runs=2)
r["days"] = {"BANKNIFTY": len(days)}
text = ac.message(r)
assert len(r["top3"]) == 3 and len(text) <= 4000 and "Winner anatomy" in text, text[:300]
print("anatomy cloud tests passed")
