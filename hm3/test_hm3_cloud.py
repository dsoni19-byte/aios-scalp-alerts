"""Store file -> core -> message on made-up data. Run: python test_hm_cloud.py (needs hm_core.py and hm_cloud.py beside it)."""
import datetime as dt
import sys
import warnings
from collections import defaultdict
from pathlib import Path

warnings.filterwarnings("ignore")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import numpy as np  # noqa: E402
import hm3_cloud as c  # noqa: E402
import hm_core as h  # noqa: E402

IST = c.IST
rng = np.random.default_rng(3)
days = [(dt.date(2024, 8, 1) + dt.timedelta(days=i)) for i in range(0, 700)]
days = [d.isoformat() for d in days if d.weekday() < 5]
walk = 50000 + np.cumsum(rng.normal(0, 8, len(days) * 376))
series = {}
for side in ("ce", "pe"):
    for off in range(-10, 11):
        series[f"{side}|{off}"] = {k: [] for k in ("timestamp", "open", "high", "low", "close", "strike", "spot")}
for n, day in enumerate(days):
    y, mo, d = map(int, day.split("-"))
    for k in range(376):
        m = 555 + k
        t = dt.datetime(y, mo, d, m // 60, m % 60, tzinfo=IST).timestamp()
        px = walk[n * 376 + k]
        atm = int(round(px / 100)) * 100
        for key, ser in series.items():
            off = int(key.split("|")[1])
            strike = atm + 100 * off
            prem = max(5.0, 300 - abs(off) * 20 + (px - atm) * (0.5 if key[:2] == "ce" else -0.5))
            for name, v in zip(ser, (t, prem, prem + 1, prem - 1, prem, strike, px)):
                ser[name].append(v)
spot, books = defaultdict(dict), defaultdict(dict)
c.add_chunk({"series": series}, spot, books)
assert max(max(bars) for bars in books[days[0]].values()) == h.EOD   # nothing after 14:30 kept
assert spot[days[0]][556] == walk[0] and 555 not in spot[days[0]]                           # price shifted one minute
packed = c.pack(books)
import hm3_core as g
r = g.study("BANKNIFTY", days, spot, packed, first="2024-09-02", last="2026-11-09", runs=2)
text = c.message({"BANKNIFTY": r})
assert r["versions"] == 36 and "BANKNIFTY" in text and len(text) <= 4000, text[:300]
print("hm3 cloud tests passed")
