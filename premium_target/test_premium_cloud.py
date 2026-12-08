"""Whole cloud path on made-up data: store file -> trades -> both windows -> message. Run: python test_premium_cloud.py"""
import datetime as dt
import sys
import warnings
from collections import defaultdict
from pathlib import Path

warnings.filterwarnings("ignore")
here = Path(__file__).resolve().parent
sys.path[:0] = [str(here), str(here.parents[1] / "research/scripts/premium_target_2026-12-08")]
import premium_cloud as c  # noqa: E402
import premium_target as p  # noqa: E402


def stamp(day, m):
    y, mo, d = map(int, day.split("-"))
    return dt.datetime(y, mo, d, m // 60, m % 60, tzinfo=p.IST).timestamp()


def fake(days):
    series = {}
    for side in ("ce", "pe"):
        for off in (0, 200):
            strike = 50000 + (off if side == "ce" else -off)
            d = {k: [] for k in ("timestamp", "open", "high", "low", "close", "strike", "spot")}
            for day in days:
                for m in range(555, 931):
                    price = 100.0 + (m - 555) * (1 if side == "pe" else -0.1)
                    for k, v in zip(d, (stamp(day, m), price, price + 1, price - 1, price, strike, 50050.0)):
                        d[k].append(v)
            series[f"{side}|{off}"] = d
    return {"series": series}


def test_whole_path():
    days = [f"{y}-03-{n:02d}" for y in (2023, 2025, 2026) for n in range(1, 29)]
    d1 = {d: (50000.0, -0.01) for d in days}
    books, spots = defaultdict(dict), defaultdict(dict)
    c.add_chunk(fake(days), d1, 100, 200, books, spots)
    assert max(max(v) for v in books[days[0]].values()) == p.EOD          # nothing after 2:30 is kept
    c.use("BANKNIFTY", d1, books, spots)
    r = c.study(p.build())
    assert r["days"] == 56 and r["older_days"] == 28 and r["close_time"] == "14:30" and r["latest_target_hit"] < "14:30"
    lead = [x for x in r["older_check"] if x["is_lead"]][0]
    # gap down, index above open at 9:16 -> fade = put; the made-up put doubles, so every trade wins on both windows
    assert lead["main"]["trades"] == 56 and lead["older"]["trades"] == 28 and lead["older"]["profit_trades_pct"] == 100
    text = c.message({"BANKNIFTY": r})
    assert "Earlier BANKNIFTY idea" in text and "2021-24" in text


if __name__ == "__main__":
    test_whole_path()
    print("PASS test_whole_path")
