"""PRICE SCALPING practice alerts -> Telegram channel "price scalping".  Alert only, never places an order.

STATUS: NOT PROVEN (owner told, owner asked to start, 2026-12-08).  Best case of the premium-target study
(main project reports/PREMIUM_TARGET_2026-12-08.md): +7,561 points in 2024-26 but only +250 in 2021-24.

Rule (the tested one):
  1. BANKNIFTY opens 0.20% or more BELOW the previous close (otherwise: one "no trade today" line)
  2. at 09:16 look at the first minute: index above the open -> buy the PUT; below -> buy the CALL (against the move)
  3. at-the-money strike of the day's open, nearest monthly expiry
  4. target = double the price, stop = 30% lower, otherwise sell at 14:30

Env: DHAN_TOKEN or (TOKEN_ENC_KEY + state/token.enc), TELEGRAM_BOT_TOKEN, PRICE_SCALPING_CHAT_ID;
DRY_RUN=1 prints; AS_OF=YYYY-MM-DD[,YYYY-MM-DD...] replays past days (use with DRY_RUN=1)."""
import datetime as dt
import os
import sys
import time

import requests

import pankaj_morning_alert as pm      # helpers only: dhan_token, post, chain, IST

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

IST = pm.IST
DRY = os.environ.get("DRY_RUN", "").lower() in ("1", "true")
AS_OF = [d.strip() for d in os.environ.get("AS_OF", "").split(",") if d.strip()]
GAP = -0.002
OPEN_MIN, ENTRY_MIN, LATEST_START, EXIT_MIN = 555, 556, 560, 870      # 09:15, 09:16, 09:20, 14:30
HOLIDAYS = {"2026-11-10", "2026-11-24", "2026-12-25",
            "2027-01-26", "2027-03-10", "2027-03-22", "2027-03-26", "2027-04-14", "2027-04-15", "2027-04-19", "2027-05-17", "2027-06-16", "2027-10-29"}                 # add the next year's list in December
FOOT = "PRACTICE ONLY - not proven on older data. No order is placed."


def hhmm(m):
    return "%02d:%02d" % (m // 60, m % 60)


def send(text):
    if DRY:
        print("[dry-run] would send:\n" + text + "\n", flush=True)
        return True
    why = ""
    for attempt in range(1, 6):
        j = {}
        try:
            j = requests.post("https://api.telegram.org/bot%s/sendMessage" % os.environ["TELEGRAM_BOT_TOKEN"].strip(), timeout=20,
                              json={"chat_id": os.environ["PRICE_SCALPING_CHAT_ID"].strip(), "text": text[:4000]}).json()
            if j.get("ok"):
                return True
            why = str(j.get("description"))[:80]
        except Exception as e:
            why = type(e).__name__          # type only: the error text holds the bot token
        print("telegram attempt %d failed: %s" % (attempt, why), flush=True)
        time.sleep(max(5 * attempt, (j.get("parameters") or {}).get("retry_after", 0)))      # Telegram 429: never retry sooner than retry_after
    return False


def minute_bars(tok, cid, sec_id, option, day):
    """{minute of day: (open, high, low, close)} for one day; START-minute stamps."""
    j = pm.post("/charts/intraday", {"securityId": str(sec_id), "exchangeSegment": "NSE_FNO" if option else "IDX_I",
                                     "instrument": "OPTIDX" if option else "INDEX", "interval": "1",
                                     "fromDate": day + " 09:00:00", "toDate": day + " 15:30:00"}, tok, cid)      # from 09:00: "from 09:15" drops the 09:15 candle
    if isinstance(j, dict) and j.get("errorCode"):
        raise RuntimeError("Dhan error %s %s" % (j.get("errorCode"), str(j.get("errorMessage"))[:60]))
    out = {}
    if isinstance(j, dict) and "close" in j:
        for t, o, h, l, c in zip(j["timestamp"], j["open"], j["high"], j["low"], j["close"]):
            x = dt.datetime.fromtimestamp(t, IST)
            if x.date().isoformat() == day:
                out[x.hour * 60 + x.minute] = (float(o), float(h), float(l), float(c))
    return out


def previous_close(tok, cid, day):
    d = dt.date.fromisoformat(day)
    j = pm.post("/charts/historical", {"securityId": "25", "exchangeSegment": "IDX_I", "instrument": "INDEX",
                                       "fromDate": (d - dt.timedelta(days=15)).isoformat(), "toDate": day}, tok, cid)
    rows = [(dt.datetime.fromtimestamp(t, IST).date().isoformat(), float(c)) for t, c in zip(j.get("timestamp", []), j.get("close", []))]
    rows = [r for r in rows if r[0] < day]
    if not rows:
        raise RuntimeError("no previous close returned")
    return rows[-1]


def decide(day_open, prev_close, price_0916):
    """-> (gap fraction, 'PE' | 'CE' | None, strike)."""
    gap = (day_open - prev_close) / prev_close
    strike = int(round(day_open / 100)) * 100
    if gap > GAP or price_0916 == day_open:
        return gap, None, strike
    return gap, ("PE" if price_0916 > day_open else "CE"), strike


def levels(price):
    return round(price * 2, 2), round(price * 0.7, 2)


def check_exit(bars, entry, upto):
    """First exit using candles up to minute `upto` (inclusive).  Stop is checked before target inside a minute."""
    target, stop = levels(entry)
    for m in sorted(x for x in bars if ENTRY_MIN <= x <= upto):
        o, h, l, c = bars[m]
        if m >= EXIT_MIN:
            return "time", o, m
        if l <= stop:
            return "stop", min(o, stop) if m > ENTRY_MIN else stop, m
        if h >= target:
            return "target", target, m
    return None


def entry_text(day, gap, side, strike, expiry, price, at):
    target, stop = levels(price)
    return ("PRICE SCALPING - %s\n"
            "BANKNIFTY opened %.2f%% down and the first minute went %s.\n\n"
            "BUY BANKNIFTY %d %s (expiry %s)\n"
            "Option price: %.2f (at %s)\n"
            "Target: %.2f (double)\n"
            "Stop loss: %.2f (30%% lower)\n"
            "If neither: sell at 2:30 PM\n\n%s"
            % (day, abs(gap) * 100, "up" if side == "PE" else "down", strike, "PUT" if side == "PE" else "CALL", expiry, price, at, target, stop, FOOT))


def exit_text(side, strike, entry, how, price, minute):
    word = {"target": "TARGET REACHED", "stop": "STOP LOSS HIT", "time": "2:30 PM - SELL NOW"}[how]
    return ("PRICE SCALPING - %s\nBANKNIFTY %d %s: bought %.2f, now %.2f (%+.1f%%, before costs), %s.\n\n%s"
            % (word, strike, "PUT" if side == "PE" else "CALL", entry, price, 100 * (price / entry - 1), hhmm(minute), FOOT))


def now_minute():
    n = dt.datetime.now(IST)
    return n.hour * 60 + n.minute


def wait_until(h, m, s):
    target = dt.datetime.now(IST).replace(hour=h, minute=m, second=s, microsecond=0)
    while dt.datetime.now(IST) < target:
        time.sleep(min(30, max(0.5, (target - dt.datetime.now(IST)).total_seconds())))


def run_day(tok, cid, day, live):
    """One day.  Returns 0 when everything that had to be sent was sent."""
    index = minute_bars(tok, cid, "25", False, day)
    if live:
        for _ in range(8):                         # the 09:15 candle can arrive a few seconds late
            if OPEN_MIN in index:
                break
            time.sleep(5)
            index = minute_bars(tok, cid, "25", False, day)
    if OPEN_MIN not in index:
        if not index:
            print(day, "no index prices: market closed, silent", flush=True)
            return 0
        raise RuntimeError("no 09:15 candle")
    day_open, price_0916 = index[OPEN_MIN][0], index[OPEN_MIN][3]
    prev_day, prev = previous_close(tok, cid, day)
    gap, side, strike = decide(day_open, prev, price_0916)
    print("%s open %.2f previous close %.2f (%s) gap %+.2f%% -> %s" % (day, day_open, prev, prev_day, gap * 100, side or "no trade"), flush=True)
    if side is None:
        reason = "first minute did not move" if gap <= GAP else "BANKNIFTY opened %+.2f%% (needs -0.20%% or lower)" % (gap * 100)
        return 0 if send("PRICE SCALPING - %s: no trade today, %s." % (day, reason)) else 1

    expiry, _, chain = pm.chain(tok, cid)
    sec_id, last = chain[strike][side]
    bars = minute_bars(tok, cid, sec_id, True, day)
    if live:
        price, at = last, dt.datetime.now(IST).strftime("%H:%M:%S")
    else:
        price, at = bars[ENTRY_MIN][0], "09:16"
    if not price > 0:
        raise RuntimeError("no option price for %d %s" % (strike, side))
    if not send(entry_text(day, gap, side, strike, expiry, price, at)):
        return 1

    while True:
        upto = now_minute() - 1 if live else EXIT_MIN
        if live:
            try:
                bars = minute_bars(tok, cid, sec_id, True, day)
            except RuntimeError as e:
                print("price check failed, trying again:", str(e)[:80], flush=True)
        done = check_exit(bars, price, upto)
        if done is None and live and now_minute() >= EXIT_MIN:
            last_min = max((m for m in bars if m <= EXIT_MIN), default=None)
            if last_min and (last_min >= EXIT_MIN - 2 or now_minute() > EXIT_MIN + 3):
                done = ("time", bars[last_min][3], last_min)
        if done:
            return 0 if send(exit_text(side, strike, price, *done)) else 1
        if not live:
            raise RuntimeError("replay found no exit")
        if now_minute() > EXIT_MIN + 10:
            send("PRICE SCALPING: could not read the option price at 2:30. Please check and close it yourself.\n\n" + FOOT)
            return 1
        time.sleep(60 - dt.datetime.now(IST).second + 3)


def main():
    if AS_OF:
        if not DRY:
            raise SystemExit("a replay needs DRY_RUN=1")
        tok, cid = pm.dhan_token()
        for day in AS_OF:
            run_day(tok, cid, day, False)
        return 0
    now = dt.datetime.now(IST)
    day = now.date().isoformat()
    if now.weekday() >= 5 or day in HOLIDAYS or now_minute() > EXIT_MIN:
        print("weekend, holiday or after 14:30: nothing to do")
        return 0
    if now_minute() > LATEST_START:
        send("PRICE SCALPING - %s: started too late for the 9:16 price, so no message today." % day)
        return 0 if DRY else 1
    wait_until(9, 16, 4)
    try:
        tok, cid = pm.dhan_token()
        return run_day(tok, cid, day, True)
    except BaseException as e:
        send("PRICE SCALPING - %s: could not read prices today (%s). No trade message." % (day, type(e).__name__))
        raise


if __name__ == "__main__":
    sys.exit(main())
