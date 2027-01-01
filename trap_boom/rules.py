"""Bank Nifty TRAP BOOM rules, FROZEN 2027-01-01 (report Addendum 15 of NK_NIFTY_SENSEX_HEDGE_TEST_2026-12-29.md). Pure functions: no network, no orders.
Back-tested, NOT proven. The live program and the past-day replay both use ONLY this file, so they cannot differ.
Minute number m: 0 = the 09:15 candle, 359 = 15:14, 360 = 15:15. A candle counts only once it is finished."""
import datetime as dt

GAP, VIX_MAX = 0.002, 15.0
GAP_MIN, FIRST, LAST, EXIT = 2, 3, 330, 360      # gap read on the 09:17 candle; crossing looked for from 09:18 to 14:45; out 15:15
STEP, LOT = 100, 30
HALF_GAP = 1.45                                 # half the buy-sell price gap in points (measured)


def hhmm(m):
    return "%02d:%02d" % divmod(555 + m, 60)


def weekly_view(closes, day):
    """Hilega Milega on weekly closes known before `day`: RSI(9) against its 21-week weighted average. +1 buy, -1 sell, 0 = too little history."""
    w, last = [], None
    for k in sorted(k for k in closes if k < day)[-900:]:
        x = dt.date.fromisoformat(k).isocalendar()[:2]
        if x == last: w[-1] = closes[k]
        else: w.append(closes[k]); last = x
    df = [b - a for a, b in zip(w, w[1:])]
    if len(df) < 32: return 0
    a = sum(max(x, 0) for x in df[:9]) / 9; b = sum(max(-x, 0) for x in df[:9]) / 9
    r = [100 * a / (a + b) if a + b else 50.0]
    for x in df[9:]:
        a = (a * 8 + max(x, 0)) / 9; b = (b * 8 + max(-x, 0)) / 9; r.append(100 * a / (a + b + 1e-9))
    return 1 if r[-1] > sum(v * k for k, v in enumerate(r[-21:], 1)) / 231 else -1


def fill(bars, upto):
    """{minute: close} -> list 0..upto, a missing minute takes the last earlier price (None before the first price; first 5 minutes take the first price)."""
    out, p = [], None
    for m in range(upto + 1):
        v = bars.get(m)
        if v is not None and v > 0: p = float(v)
        out.append(p)
    f = next((i for i, v in enumerate(out[:6]) if v is not None), None)
    if f: out[:f] = [out[f]] * f
    return out


def evaluate(bars, prev_close, weekly, vix, done):
    """State of the day from finished candles 0..done. -> dict(state, why, ...)
    WAIT = still possible; NO = no trade today (final); SIGNAL = first crossing with every rule met (final)."""
    n = fill(bars, min(done, LAST))
    if done < GAP_MIN or n[GAP_MIN] is None: return dict(state="WAIT", code="early", why="waiting for the 09:17 candle")
    gap = n[GAP_MIN] / prev_close - 1; r = dict(gap=gap, prev=prev_close, weekly=weekly)
    if abs(gap) < GAP: return dict(r, state="NO", code="gap", why="opening gap only %+.2f%% (needs 0.20%% or more)" % (100 * gap))
    side = -1 if gap > 0 else 1; r["side"] = side
    if weekly == 0: return dict(r, state="NO", code="history", why="not enough weekly history to read the weekly view")
    if weekly != side:
        return dict(r, state="NO", code="weekly", why="gap %+.2f%% could only give a %s trade, but the weekly view is %s" % (100 * gap, "CALL" if side > 0 else "PUT", "BUY" if weekly > 0 else "SELL"))
    for m in range(FIRST, len(n)):
        if side * (n[m] - prev_close) > 0:
            r.update(minute=m, index=n[m]); v = fill(vix, m)[m] if vix else None
            if v is None: return dict(r, state="NO", code="novix", why="trap came at %s but India VIX is missing, so the rule cannot be checked" % hhmm(m))
            r["vix"] = v
            if v >= VIX_MAX: return dict(r, state="NO", code="vix", why="trap came at %s but India VIX is %.2f (must be below 15)" % (hhmm(m), v))
            return dict(r, state="SIGNAL", code="signal", strike=int(round(n[m] / STEP)) * STEP, type="CE" if side > 0 else "PE", why="")
    if done >= LAST: return dict(r, state="NO", code="nocross", why="the index never crossed back through yesterday's close before 14:45")
    return dict(r, state="WAIT", code="wait", why="")


def fee(value, sell):
    return (20 + (.0003553 + 1e-6) * value) * 1.18 + (.0015 if sell else .00003) * value


def net(buy, sell, lots=1):
    """Rupees after charges and the usual price gap, per the back-test."""
    q = LOT * lots
    return (sell - buy) * q - fee(buy * q, False) - fee(sell * q, True) - 2 * HALF_GAP * q
