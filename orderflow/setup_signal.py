"""09:17 opening order-flow setup -> one practice message a day. Same rules as orderflow_0917.py (fixed before testing).
Pure text builder: no network, no orders. Buy/sell split is the recorder's approximation; the setup is NOT proven."""
THRESH, MIN_RISK, MAX_RISK = 0.10, 30.0, 200.0
WARN = "PRACTICE ONLY - not proven, do not trade on this. Buy/sell figures are estimates."


def near_bars(table):
    """-> {minute: (open, high, low, close, buy, sell)} of the current-month BANKNIFTY future (the same choice as
    the Order Flow and Delta messages, INC-20261230-126)."""
    from orderflow_recorder import current_month
    sym = current_month({r[0] for r in table[1:] if r[1] >= "09:15"}, "BANKNIFTY")
    if not sym:
        return None, {}
    return sym, {r[1]: (float(r[2]), float(r[3]), float(r[4]), float(r[5]), float(r[6]), float(r[7])) for r in table[1:] if r[0] == sym}


def signal_text(day, table, gap=False):
    """-> message, or None while the 09:17 price is not there yet (only needed when there is a trade)."""
    from orderflow_recorder import month_name
    sym, b = near_bars(table)
    head = f"9:17 SETUP {day} ({month_name(sym or 'BANKNIFTY')})\n"
    if gap:
        return head + "NO SIGNAL: the data feed broke during 09:15-09:17.\n" + WARN
    if "09:15" not in b or "09:16" not in b:
        return head + "NO SIGNAL: opening minute data is missing.\n" + WARN
    a, c2 = b["09:15"], b["09:16"]
    buy, sell = a[4] + c2[4], a[5] + c2[5]
    if buy + sell <= 0:
        return head + "NO SIGNAL: no buy/sell volume.\n" + WARN
    imb, o, c = (buy - sell) / (buy + sell), a[0], c2[3]
    info = f"Buying minus selling {imb * 100:+.0f}%, price {o:.0f} to {c:.0f}"
    side = 1 if imb >= THRESH and c > o else (-1 if imb <= -THRESH and c < o else 0)
    if not side:
        return head + f"NO TRADE today.\n{info}\n" + WARN
    if "09:17" not in b:
        return None
    entry = b["09:17"][0]
    stop = min(a[2], c2[2]) if side == 1 else max(a[1], c2[1])
    risk = (entry - stop) * side
    if not MIN_RISK <= risk <= MAX_RISK:
        return head + f"NO TRADE today: stop distance {risk:.0f} points (allowed 30 to 200).\n{info}\n" + WARN
    return (head + f"{'BUY' if side == 1 else 'SELL'} near {entry:.1f}\nStop {stop:.1f}\nTarget {entry + 2 * risk * side:.1f} (1:2)\n"
            f"Close by 09:30 if neither is hit.\n{info}\n" + WARN)
