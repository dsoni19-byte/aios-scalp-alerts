"""Bank Nifty TRAP BOOM alert -> Telegram channel ALGO. ALERT ONLY: this program contains no order call of any kind.
MODE=watch (start about 09:10): 09:18 message (can today qualify, or why not), then the entry message when the rules are met; ends as soon as the day is decided.
MODE=trial both parts once, print only. MODE=exit (start about 15:05): works the whole day out again from the candles, waits for 15:15, sends the sell message with the result.
Env: DHAN_TOKEN or TOKEN_ENC_KEY + STATE_DIR/token.enc, DHAN_CLIENT_ID, TELEGRAM_BOT_TOKEN, ALGO_CHAT_ID. DRY_RUN=1 (the DEFAULT) prints instead of sending."""
import base64, datetime as dt, json, os, re, sys, time
from zoneinfo import ZoneInfo
import rules as R
IST = ZoneInfo("Asia/Kolkata"); DH = "https://api.dhan.co/v2"
BN, VIX = "25", "21"
HOLIDAYS = {"2027-01-26", "2027-03-10", "2027-03-22", "2027-03-26", "2027-04-14", "2027-04-15", "2027-04-19", "2027-05-17", "2027-06-16", "2027-10-29"}   # config/exchange_published_holidays.yaml; add 2028 in Dec 2027
LATE_OK = 10                                    # minutes: the back-test held when bought up to 10 minutes late
FOOT = "\n\nAlert only, no order was placed. Back-tested, NOT proven: about 45 of 100 past trades lost, worst Rs 5,582 a lot."


class DataError(Exception): pass


def show(*a):
    """Print. In the public cloud log every digit becomes #, so no market price is published there."""
    t = " ".join(str(x) for x in a); print(re.sub(r"\d", "#", t) if os.environ.get("GITHUB_ACTIONS") else t, flush=True)


class Dhan:
    """Read-only price calls. `gate` is called before every request (on the PC it is the project's shared limiter)."""
    def __init__(s, token, client, gate=lambda: None, sleep=time.sleep):
        s.h = {"access-token": token, "client-id": client, "Content-Type": "application/json", "Accept": "application/json"}; s.gate = gate; s.sleep = sleep
    def post(s, path, body):
        import requests
        why = ""
        for a in range(4):
            s.gate()
            try:
                r = requests.post(DH + path, headers=s.h, json=body, timeout=20)
            except (requests.Timeout, requests.ConnectionError) as e:
                why = type(e).__name__; s.sleep(3 * (a + 1)); continue
            if r.status_code in (401, 403): raise DataError("Dhan login was refused (%d)" % r.status_code)
            if r.status_code == 429 or r.status_code >= 500: why = "HTTP %d" % r.status_code; s.sleep(3 * (a + 1)); continue
            try: return r.json()
            except ValueError: why = "bad reply"; s.sleep(3 * (a + 1))
        raise DataError("Dhan did not answer (%s)" % why)
    def minutes(s, sec, day, seg="IDX_I", ins="INDEX"):
        j = s.post("/charts/intraday", {"securityId": str(sec), "exchangeSegment": seg, "instrument": ins, "interval": "1", "fromDate": day + " 09:14:00", "toDate": day + " 15:30:00"})
        o = {}
        for t, c in zip(j.get("timestamp") or [], j.get("close") or []):
            x = dt.datetime.fromtimestamp(t, IST); m = x.hour * 60 + x.minute - 555
            if x.date().isoformat() == day and 0 <= m < 375 and c and c > 0: o[m] = float(c)
        return o
    def daily(s, day):
        a = (dt.date.fromisoformat(day) - dt.timedelta(days=1500)).isoformat()
        j = s.post("/charts/historical", {"securityId": BN, "exchangeSegment": "IDX_I", "instrument": "INDEX", "expiryCode": 0, "fromDate": a, "toDate": day})
        return {dt.datetime.fromtimestamp(t, IST).date().isoformat(): float(c) for t, c in zip(j.get("timestamp") or [], j.get("close") or []) if c and c > 0}
    def expiry(s, day):
        e = [x for x in (s.post("/optionchain/expirylist", {"UnderlyingScrip": int(BN), "UnderlyingSeg": "IDX_I"}).get("data") or []) if x >= day]
        if not e: raise DataError("no expiry list")
        return min(e)
    def option(s, strike, typ, day, expiry):
        s.sleep(3.2); d = s.post("/optionchain", {"UnderlyingScrip": int(BN), "UnderlyingSeg": "IDX_I", "Expiry": expiry}).get("data") or {}
        q = next((v.get(typ.lower()) for k, v in (d.get("oc") or {}).items() if round(float(k)) == strike), None)
        if not q: raise DataError("no option price for %d %s" % (strike, typ))
        return dict(ltp=float(q.get("last_price") or 0), bid=float(q.get("top_bid_price") or 0), ask=float(q.get("top_ask_price") or 0), sec=q.get("security_id"))


def token():
    t = os.environ.get("DHAN_TOKEN", "").strip()
    if not t:
        from cryptography.fernet import Fernet
        t = Fernet(os.environ["TOKEN_ENC_KEY"].strip().encode()).decrypt(open(os.path.join(os.environ.get("STATE_DIR", "state"), "token.enc"), "rb").read()).decode().strip()
    try: p = t.split(".")[1]; c = str(json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4))).get("dhanClientId") or "")
    except Exception: c = ""
    return t, c or os.environ.get("DHAN_CLIENT_ID", "").strip()


def telegram(text, sleep=time.sleep):
    if os.environ.get("DRY_RUN", "1").strip().lower() not in ("0", "false"):
        show("[DRY RUN, not sent]\n" + text + "\n"); return True
    import requests
    j = {}
    for a in range(1, 6):
        try:
            j = requests.post("https://api.telegram.org/bot%s/sendMessage" % os.environ["TELEGRAM_BOT_TOKEN"].strip(), timeout=20, json={"chat_id": os.environ["ALGO_CHAT_ID"].strip(), "text": text[:4000]}).json()
            if j.get("ok"): return True
        except Exception as e: j = {"description": type(e).__name__}            # never print the address: it holds the bot key
        print("telegram try %d failed: %s" % (a, str(j.get("description"))[:80]), flush=True); sleep(max(5 * a, (j.get("parameters") or {}).get("retry_after", 0)))
    return False


class Sent:
    """Remembers which messages went out today, so a restart does not repeat them."""
    def __init__(s, path): s.path = path
    def all(s):
        try: return json.load(open(s.path))
        except (OSError, ValueError): return {}
    def add(s, day, kind):
        d = {day: (s.all().get(day) or []) + [kind]}; os.makedirs(os.path.dirname(s.path) or ".", exist_ok=True); json.dump(d, open(s.path + ".tmp", "w")); os.replace(s.path + ".tmp", s.path)
    def has(s, day, kind): return kind in (s.all().get(day) or [])


class Algo:
    def __init__(s, feed, send, sent, now=lambda: dt.datetime.now(IST), sleep=time.sleep):
        s.f, s.send, s.sent, s.now, s.sleep = feed, send, sent, now, sleep; s.exp = None
    def expiry(s, day):                          # nearest Bank Nifty expiry, asked once; None if Dhan does not answer
        if s.exp is None:
            try: s.exp = s.f.expiry(day)
            except DataError as e: show("expiry problem:", e)
        return s.exp
    def contract(s, r, day):
        e = s.expiry(day)
        return "Strike: %d %s\nExpiry: %s" % (r["strike"], "CALL" if r["type"] == "CE" else "PUT", dt.date.fromisoformat(e).strftime("%d %b %Y") if e else "nearest Bank Nifty expiry (date not available, check your screen)")
    def out(s, day, kind, text):
        if s.sent.has(day, kind): print("already sent today:", kind); return True
        ok = s.send(text)
        if ok: s.sent.add(day, kind)
        return ok
    def done(s):                                 # number of the last FINISHED candle
        n = s.now(); return n.hour * 60 + n.minute - 555 - 1
    def setup(s, day):
        c = {k: v for k, v in s.f.daily(day).items() if k < day}
        d = dt.date.fromisoformat(day)
        for k in range(1, 6):
            p = (d - dt.timedelta(days=k)).isoformat(); b = s.f.minutes(BN, p)
            if b and len(b) < 300 and min(b) < 200: raise DataError("yesterday's prices (%s) are incomplete" % p)      # never fall back silently to an older day
            if len(b) >= 300:                                                      # an evening-only special session is skipped, as in the back-test
                pc = R.fill(b, 374)[374]; c[p] = pc; return pc, R.weekly_view(c, day)      # the back-test used the 15:29 candle as yesterday's close
        raise DataError("no finished session found in the last five days")
    def state(s, day, pc, wk, done):
        b = {m: v for m, v in s.f.minutes(BN, day).items() if m <= done}                   # drops the candle still forming
        r = R.evaluate(b, pc, wk, {}, done)
        if r["code"] == "novix": r = R.evaluate(b, pc, wk, {m: v for m, v in s.f.minutes(VIX, day).items() if m <= done}, done)
        have = max(b) if b else -1
        return r, have
    def watch(s, day=None, late=False):
        n = s.now(); day = day or n.date().isoformat(); name = n.strftime("%d %b %Y"); T = "TRAP BOOM, Bank Nifty, %s\n\n" % name
        if n.weekday() >= 5 or day in HOLIDAYS: print("market closed: silent"); return 0
        if s.done() > R.LAST + 5 and not late: print("after 14:50: nothing to watch"); return 0
        pc = None; fails = 0; stale = 0
        while True:
            w = 555 + R.GAP_MIN + 1 - (s.now().hour * 60 + s.now().minute)
            if w > 0: s.sleep(w * 60 - s.now().second + 4); continue
            done = s.done()
            try:
                if pc is None: pc, wk = s.setup(day)
                r, have = s.state(day, pc, wk, min(done, R.LAST)); fails = 0
            except DataError as e:
                fails += 1; show("data problem", fails, e)
                if fails == 5: s.out(day, "problem", T + "WARNING: prices are not coming (%s). I keep trying, but a signal could be missed today." % e)
                if done > R.LAST + 5: return 1
                s.sleep(60); continue
            if have < 0:
                if done > 20: print("no prices by 09:36, treating as a holiday: silent"); return 0
                s.sleep(60); continue
            if have < min(done, R.LAST) - 5:
                stale += 1
                if stale == 1: s.out(day, "stale", T + "WARNING: index prices stopped at %s. Today's signal may come late." % R.hhmm(have))
            if r["state"] == "NO" and r["code"] in ("gap", "weekly", "history"):
                return 0 if s.out(day, "morning", T + "NO TRADE today: %s." % r["why"] + FOOT) else 1
            if r["state"] == "SIGNAL": return 0 if s.entry(day, T, r) else 1
            if r["state"] == "NO": return 0 if s.out(day, "final", T + "NO TRADE today: %s." % r["why"] + FOOT) else 1
            if r["code"] == "wait" and not s.sent.has(day, "morning"):
                s.out(day, "morning", T + "WATCHING: gap %+.2f%% and the weekly view is %s, so a trade is possible.\nIf Bank Nifty goes %s %.0f before 14:45 with VIX below 15, I will send a BUY %s message.\n%s\nNothing to do now."
                      % (100 * r["gap"], "BUY" if wk > 0 else "SELL", "above" if r["side"] > 0 else "below", pc, "CALL" if r["side"] > 0 else "PUT",
                         s.contract(dict(strike=int(round(pc / R.STEP)) * R.STEP, type="CE" if r["side"] > 0 else "PE"), day).replace("Strike:", "Likely strike:")) + FOOT)
            s.sleep(64 - s.now().second if s.now().second > 4 else 4 - s.now().second + 60)
    def entry(s, day, T, r):
        late = s.done() - r["minute"]; cp = "CALL" if r["type"] == "CE" else "PUT"; con = s.contract(r, day)
        why = "Gap %+.2f%%, crossed yesterday's close %.0f at %s, weekly view %s, VIX %.2f." % (100 * r["gap"], r["prev"], R.hhmm(r["minute"]), "BUY" if r["weekly"] > 0 else "SELL", r["vix"])
        if late > LATE_OK:
            return s.out(day, "entry", T + "SIGNAL MISSED: the BUY %s signal came at %s, %d minutes ago. Too late, do not chase it.\n%s\n%s" % (cp, R.hhmm(r["minute"] + 1), late, con, why) + FOOT)
        px = "Price: not available, check your screen"
        try:
            if s.exp:
                o = s.f.option(r["strike"], r["type"], day, s.exp); p = o["ask"] or o["ltp"]
                if p: px = "Price: about %.1f (one lot of %d costs about Rs %s)" % (p, R.LOT, format(round(p * R.LOT), ","))
        except DataError as e: px += " (%s)" % e
        return s.out(day, "entry", T + "SIGNAL at %s: BUY BANK NIFTY %s\n%s\n%s\nSell: 15:15 today. I will remind you.\n%s%s" % (R.hhmm(r["minute"] + 1), cp, con, px, "This message is %d minutes late.\n" % late if late > 1 else "", why) + FOOT)
    def exit(s, day=None):
        n = s.now(); day = day or n.date().isoformat(); T = "TRAP BOOM, Bank Nifty, %s\n\n" % n.strftime("%d %b %Y")
        if n.weekday() >= 5 or day in HOLIDAYS: print("market closed: silent"); return 0
        try: pc, wk = s.setup(day); r, have = s.state(day, pc, wk, min(s.done(), R.LAST))
        except DataError as e: return 0 if s.out(day, "exit", T + "Could not check today's trade (%s). If you bought on today's signal, the rule is to sell at 15:15." % e) else 1
        if have < 0 or r["state"] != "SIGNAL": show("no trade today:", r.get("why")); return 0
        w = 555 + R.EXIT - (s.now().hour * 60 + s.now().minute)
        if w > 0: s.sleep(w * 60 - s.now().second + 2)
        cp = "CALL" if r["type"] == "CE" else "PUT"; con = s.contract(r, day); res = "Price not available, check your screen."
        try:
            if not s.exp: raise DataError("no expiry date")
            o = s.f.option(r["strike"], r["type"], day, s.exp); b = s.f.minutes(o["sec"], day, "NSE_FNO", "OPTIDX") if o["sec"] else {}; e = R.fill(b, r["minute"] + 1)[-1]; x = o["bid"] or o["ltp"]
            if e and x: res = "Price about %.1f. At %s it was %.1f, so one lot is about Rs %s after charges." % (x, R.hhmm(r["minute"] + 1), e, format(round(R.net(e, x)), "+,"))
        except DataError as e: res += " (%s)" % e
        return 0 if s.out(day, "exit", T + "SELL NOW: BANK NIFTY %s (bought on the %s signal)\n%s\n%s" % (cp, R.hhmm(r["minute"] + 1), con, res) + FOOT) else 1


def main():
    a = Algo(Dhan(*token()), telegram, Sent(os.path.join(os.environ.get("STATE_DIR", "state"), "trap_boom_sent.json")))
    m = os.environ.get("MODE", "watch")
    if m == "trial":                              # one check of both parts; can never send
        os.environ["DRY_RUN"] = "1"; x = a.watch(late=True); y = a.exit(); print("trial finished: watch code", x, "exit code", y); return x or y
    return a.exit() if m == "exit" else a.watch()


if __name__ == "__main__": sys.exit(main())
