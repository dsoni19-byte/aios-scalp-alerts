"""Store file -> core -> message on made-up data. Run: python test_expiry_cloud.py"""
import datetime as dt
import sys
from collections import defaultdict
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import numpy as np
import expiry_cloud as ec
import expiry_core as c

IST, rng = ec.IST, np.random.default_rng(9)
days = [d.isoformat() for d in (dt.date(2024, 6, 3) + dt.timedelta(days=i) for i in range(500)) if d.weekday() < 5]
series = {f"{s}|{o}": {k: [] for k in ("timestamp", "open", "close", "strike", "spot")} for s in ("ce", "pe") for o in range(-10, 11)}
for n, day in enumerate(days):
    y, mo, d = map(int, day.split("-"))
    wd = dt.date(y, mo, d).weekday()
    px = 25000 + k0 if (k0 := 0) else 25000.0
    for k in range(376):
        m = 555 + k
        t = dt.datetime(y, mo, d, m // 60, m % 60, tzinfo=IST).timestamp()
        for key, ser in series.items():
            off = int(key.split("|")[1])
            prem = max(1.0, (40 if wd == 1 else 100) - abs(off) * (4 if wd == 1 else 8) + rng.normal(0, 0.3))
            for name, v in zip(ser, (t, prem, prem, (round(px / 50) + off) * 50, px + (k if k < 100 else 100))):
                ser[name].append(v)
daily = defaultdict(dict)
ec.add_chunk({"series": series}, "NIFTY", daily)
x = daily[days[0]]
assert x["open"] == 25000.0 and x["s0920"] > 0 and set(x["e"]) == {750, 810}
tk = x["e"][810]["tk"]
assert ("ce", 0.01) in tk and tk[("ce", 0.01)][0][0] == 810 and tk[("ce", 0.01)][0][-1] == 929
assert abs(x["e"][810]["s"] - 25100.0) < 1e-6                       # index of minute E-1 (capped at +100 in this fake)
r = c.study("NIFTY", sorted(daily), daily)
assert r["versions"] == 108 and r["calendar"]["found"] > 20 and r["calendar"]["share_on_rule_weekday"] == 100, r["calendar"]
text = ec.message({"NIFTY": r})
assert "NIFTY" in text and len(text) <= 4000, text[:300]
print("expiry cloud tests passed", r["calendar"]["found"], r["valid"])
