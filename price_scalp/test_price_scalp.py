"""Rule and flow checks with made-up prices. Run: python test_price_scalp.py"""
import os
import sys
from pathlib import Path

here = Path(__file__).resolve().parent
sys.path[:0] = [str(here), str(here.parent), str(here.parent / "pankaj_morning")]
import price_scalp_alert as a  # noqa: E402


def test_rule():
    assert a.decide(49860, 50000, 49870)[1:] == ("PE", 49900)      # gap -0.28%, first minute up -> put
    assert a.decide(49860, 50000, 49800)[1] == "CE"
    assert a.decide(49950, 50000, 49900)[1] is None                # gap only -0.10%
    assert a.decide(50200, 50000, 50300)[1] is None                # gap up
    assert a.decide(49850, 50000, 49850)[1] is None                # first minute flat
    assert a.levels(400.0) == (800.0, 280.0)


def test_exits():
    bars = {556: (100, 110, 90, 100), 557: (100, 205, 60, 100)}
    assert a.check_exit(bars, 100, 556) is None
    assert a.check_exit(bars, 100, 557)[0] == "stop"               # both touched in one minute: stop first
    assert a.check_exit({556: (100, 201, 90, 150)}, 100, 556) == ("target", 200, 556)
    assert a.check_exit({556: (100, 110, 90, 100), 600: (50, 55, 40, 45)}, 100, 700) == ("stop", 50, 600)
    assert a.check_exit({556: (100, 110, 90, 100), 870: (120, 300, 1, 120)}, 100, 870) == ("time", 120, 870)


def test_asks_from_before_the_open():
    seen = []
    old = a.pm.post
    a.pm.post = lambda path, body, *x: seen.append(body) or {}
    a.minute_bars("t", "c", "25", False, "2026-12-08")
    a.pm.post = old
    assert seen[0]["fromDate"] == "2026-12-08 09:00:00"


def test_replay_messages():
    sent = []
    a.send = lambda t: sent.append(t) or True
    a.previous_close = lambda *x: ("2026-12-07", 50000.0)
    a.pm.chain = lambda *x: ("2026-12-29", 49850.0, {49900: {"PE": (1, 400.0), "CE": (2, 380.0)}})
    index = {555: (49860.0, 49880.0, 49840.0, 49870.0)}
    option = {556: (400.0, 410.0, 390.0, 405.0), 600: (700.0, 820.0, 690.0, 810.0)}
    a.minute_bars = lambda tok, cid, sec, is_opt, day: option if is_opt else index
    assert a.run_day("t", "c", "2026-12-08", False) == 0
    assert "BANKNIFTY 49900 PUT" in sent[0] and "Option price: 400.00" in sent[0] and "Target: 800.00" in sent[0] and "280.00" in sent[0]
    assert "TARGET REACHED" in sent[1] and "+100.0%" in sent[1]
    a.previous_close = lambda *x: ("2026-12-07", 49800.0)
    sent.clear()
    assert a.run_day("t", "c", "2026-12-08", False) == 0 and "no trade today" in sent[0]


if __name__ == "__main__":
    os.environ.pop("AS_OF", None)
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
