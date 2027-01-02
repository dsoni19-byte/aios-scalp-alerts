"""Nifty-Sensex hedge (our version), rules FROZEN 2027-01-02: report NK_NIFTY_SENSEX_HEDGE_TEST_2026-12-29.md, Addenda 12 and 16. Pure functions: no network, no orders.
Back-tested, NOT proven. The live program and the past-day replay both use ONLY this file, so they cannot differ.
Minute m: 0 = the 09:15 candle, 31 = 09:46, 360 = 15:15. A candle counts only once it is finished.
One set = BUY 3 lots Sensex at-the-money call + BUY 2 lots Nifty put about 300 points in the money, both nearest weekly expiry. Nothing is sold."""
MARKS = tuple(range(31, 272, 30))               # 09:46, 10:16 ... 13:46
MIN_CHEAP, TARGET, EXIT, LATE_OK = 30.0, 6000.0, 360, 3
STEP = {"NIFTY": 50, "SENSEX": 100}; QTY = {"NIFTY": 130, "SENSEX": 60}; LOTS = {"NIFTY": 2, "SENSEX": 3}
HALF = {"NIFTY": .40, "SENSEX": .72}            # half the buy-sell gap in points (measured)
EX = {"NIFTY": .0003553, "SENSEX": .000325}     # exchange charge


def hhmm(m): return "%02d:%02d" % divmod(555 + m, 60)


def atm(u, s): return int(round(s / STEP[u])) * STEP[u]


def eligible(nifty_expiry, sensex_expiry): return nifty_expiry < sensex_expiry


def forward(s, get):
    """Nifty level implied by options: middle of three strikes, both options traded in that very minute. get(type, strike) -> price or None"""
    k0 = atm("NIFTY", s); v = []
    for k in (k0 - 50, k0, k0 + 50):
        c, p = get("ce", k), get("pe", k)
        if c and p: v.append(k + c - p)
    v.sort(); n = len(v)
    return None if not n else v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


def put_strikes(s):
    """deep puts 200 to 500 points in the money, nearest to 300 first"""
    ks = range(int(s // 50) * 50, int(s) + 600, 50)
    return [k for _, k in sorted((abs(k - s - 300), k) for k in ks if 200 <= k - s <= 500)]


def recent(bars, m):
    """last traded price in the minute or the five before it"""
    return next((bars[i] for i in range(m, max(0, m - 5) - 1, -1) if bars.get(i)), None)


def put_cost(k, F, call, seen):
    """we never assume a bargain: the higher of the traded price and the fair price"""
    fair = max(k - F, .05) + call if F and call else None
    return max(x for x in (fair, seen) if x) if fair or seen else None


def fee(u, value, sell): return (20 + (EX[u] + 1e-6) * value) * 1.18 + (.0015 if sell else .00003) * value


def net(call_buy, put_buy, call_now, put_now):
    """rupees for one set after charges and the usual price gap"""
    t = 0.
    for u, b, x in (("SENSEX", call_buy, call_now), ("NIFTY", put_buy, put_now)):
        q = QTY[u]; t += (x - b) * q - fee(u, b * q, False) - fee(u, x * q, True) - 2 * HALF[u] * q
    return t
