"""Nifty-Sensex hedge alert -> Telegram channel ALGO. ALERT ONLY: this program contains no order call of any kind.
One start about 09:40: says if a trade is possible today, sends BUY when the rules are met, then checks every minute and sends CLOSE at Rs 6,000 profit for the full set, else at 15:15.
A restart works the day out again from the candles. Env: DHAN_TOKEN or TOKEN_ENC_KEY + STATE_DIR/token.enc, DHAN_CLIENT_ID, TELEGRAM_BOT_TOKEN, ALGO_CHAT_ID. DRY_RUN=1 (the DEFAULT) prints instead of sending."""
import base64, datetime as dt, json, os, re, sys, time
from zoneinfo import ZoneInfo
import rules as R
IST = ZoneInfo("Asia/Kolkata"); DH = "https://api.dhan.co/v2"
SCRIP = {"NIFTY": "13", "SENSEX": "51"}; SEG = {"NIFTY": "NSE_FNO", "SENSEX": "BSE_FNO"}
HOLIDAYS = {"2027-01-26", "2027-03-10", "2027-03-22", "2027-03-26", "2027-04-14", "2027-04-15", "2027-04-19", "2027-05-17", "2027-06-16", "2027-10-29"}   # config/exchange_published_holidays.yaml; add 2028 in Dec 2027
FOOT = "\n\nAlert only, no order was placed. Back-tested, NOT proven: about half of 95 past trades lost, worst Rs 6,580 a set."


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
    def expiry(s, u, day):
        e = [x for x in (s.post("/optionchain/expirylist", {"UnderlyingScrip": int(SCRIP[u]), "UnderlyingSeg": "IDX_I"}).get("data") or []) if x >= day]
        if not e: raise DataError("no %s expiry list" % u)
        return min(e)
    def chain(s, u, expiry):
        """{(ce/pe, strike): dict(sec, bid, ask, ltp)}"""
        s.sleep(3.2); d = s.post("/optionchain", {"UnderlyingScrip": int(SCRIP[u]), "UnderlyingSeg": "IDX_I", "Expiry": expiry}).get("data") or {}; o = {}
        for k, v in (d.get("oc") or {}).items():
            for t in ("ce", "pe"):
                q = v.get(t) or {}
                if q.get("security_id"): o[t, round(float(k))] = dict(sec=q["security_id"], bid=float(q.get("top_bid_price") or 0), ask=float(q.get("top_ask_price") or 0), ltp=float(q.get("last_price") or 0))
        if not o: raise DataError("no %s option list" % u)
        return o
    def index(s, u, day): return s.minutes(SCRIP[u], day)
    def option(s, u, sec, day): return s.minutes(sec, day, SEG[u], "OPTIDX")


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


def money(x): return format(round(x), ",")
def signed(x): return ("profit Rs " if x >= 0 else "loss Rs ") + money(abs(x))
def nice(e): return dt.date.fromisoformat(e).strftime("%d %b %Y")


class Algo:
    def __init__(s, feed, send, sent, now=lambda: dt.datetime.now(IST), sleep=time.sleep):
        s.f, s.send, s.sent, s.now, s.sleep = feed, send, sent, now, sleep; s.ids = {}; s.exp = {}
    def out(s, day, kind, text):
        if s.sent.has(day, kind): print("already sent today:", kind); return True
        ok = s.send(text)
        if ok: s.sent.add(day, kind)
        else: s.failed = True
        return ok
    def done(s): n = s.now(); return n.hour * 60 + n.minute - 556                      # last FINISHED candle
    def until(s, m, sec=4):                                                            # wait for the start of minute m
        w = (555 + m) * 60 + sec - (s.now().hour * 3600 + s.now().minute * 60 + s.now().second)
        if w > 0: s.sleep(w)
    def bars(s, u, typ, k, upto):
        if u not in s.ids or (typ, k) not in s.ids[u]: s.ids[u] = {**s.ids.get(u, {}), **s.f.chain(u, s.exp[u])}
        q = s.ids[u].get((typ, k))
        return {m: v for m, v in s.f.option(u, q["sec"], s.day).items() if m <= upto} if q else {}
    def spot(s, u, m):
        for a in range(4):
            b = {i: v for i, v in s.f.index(u, s.day).items() if i <= m}
            if m in b: return b[m], True
            if a < 3: s.sleep(5)                                                       # the newest candle can come a few seconds late
        k = [i for i in b if i > m - 5]
        if k: return b[max(k)], True
        return None, bool(b)
    def forward(s, n, m): return R.forward(n, lambda t, k: s.bars("NIFTY", t, k, m).get(m))
    def check(s, t0):
        """one half-hour check on the finished candle t0"""
        n, any_ = s.spot("NIFTY", t0)
        if n is None: 
            if not any_: return dict(state="EMPTY")
            raise DataError("Nifty price for %s is missing" % R.hhmm(t0))
        F = s.forward(n, t0)
        if F is None: return dict(state="NO", cheap=None)
        r = dict(state="NO", cheap=F - n, t0=t0)
        if F - n < R.MIN_CHEAP: return r
        for t in (t0, t0 + 1):                                                         # strikes: this minute; if an option did not trade, the next one (the back-test's own entry minute)
            if t > t0: s.until(t + 1); n, _ = s.spot("NIFTY", t)
            x, _ = s.spot("SENSEX", t)
            if x is None or n is None: raise DataError("index price for %s is missing" % R.hhmm(t))
            kc = R.atm("SENSEX", x); kp = next((k for k in R.put_strikes(n) if s.bars("NIFTY", "pe", k, t).get(t)), None)
            if kp is not None and R.recent(s.bars("SENSEX", "ce", kc, t), t): return dict(r, state="SIGNAL", kc=kc, kp=kp)
        return dict(r, untraded=True)
    def quote(s):
        """live prices of both options now: {u: dict(bid, ask, ltp)}"""
        return {u: s.f.chain(u, s.exp[u]).get(k) or {} for u, k in (("SENSEX", ("ce", s.sig["kc"])), ("NIFTY", ("pe", s.sig["kp"])))}
    def legs(s): return ("1) SENSEX %d CALL, expiry %s: 3 lots (60)" % (s.sig["kc"], nice(s.exp["SENSEX"])), "2) NIFTY %d PUT, expiry %s: 2 lots (130)" % (s.sig["kp"], nice(s.exp["NIFTY"])))
    def watch(s, day=None):
        n = s.now(); s.day = day = day or n.date().isoformat(); s.T = T = "NIFTY-SENSEX HEDGE, %s\n\n" % nice(day); s.failed = False
        if dt.date.fromisoformat(day).weekday() >= 5 or day in HOLIDAYS: print("market closed: silent"); return 0
        if s.done() >= R.EXIT: print("after 15:15: nothing to do"); return 0
        best = None; told = False; unread = 0
        for t0 in R.MARKS:
            s.until(t0 + 1); r = None; fails = 0; last = t0 == R.MARKS[-1]
            while r is None:
                try:
                    for u in ("NIFTY", "SENSEX"):
                        if u not in s.exp: s.exp[u] = s.f.expiry(u, day)
                    if not R.eligible(s.exp["NIFTY"], s.exp["SENSEX"]):
                        if not s.f.index("NIFTY", day): print("no prices today, treating as a holiday: silent"); return 0
                        s.out(day, "morning", T + "NO TRADE today: this needs Nifty to expire before Sensex. Next expiries: Nifty %s, Sensex %s." % (nice(s.exp["NIFTY"]), nice(s.exp["SENSEX"])) + FOOT); return int(s.failed)
                    r = s.check(t0)
                except DataError as e:
                    fails += 1; show("data problem", fails, e)
                    if fails == 5: s.out(day, "problem", T + "WARNING: prices are not coming (%s). I keep trying, but a signal could be missed today." % e)
                    if s.done() >= t0 + (27 if not last else 60): unread += 1; r = dict(state="NO", cheap=None); break
                    s.sleep(30)
            if r["state"] == "EMPTY":
                print("no prices today, treating as a holiday: silent"); return 0
            if r["state"] == "SIGNAL": s.sig = r; s.entry(); s.follow(); return int(s.failed)
            c = r.get("cheap")
            if c is not None: best = c if best is None else max(best, c)
            if not told and not last and s.done() < t0 + 30:
                told = True; s.out(day, "morning", T + "WATCHING: a trade is possible today, but not yet.\nThe Nifty put must be 30 or more points cheap; at %s it was %s.\nI check every half hour until 13:46 and will send a BUY message with strikes if it comes.\nNothing to do now." % (R.hhmm(t0 + 1), "%.0f points" % c if c is not None else "not readable") + FOOT)
        s.out(day, "final", T + "NO TRADE today: %s%s" % ("the Nifty put was never 30 points cheap (most: %.0f)." % best if best is not None and best < R.MIN_CHEAP else "the options needed were not trading properly." if best is not None else "option prices could not be read.", " %d of %d checks had no prices." % (unread, len(R.MARKS)) if unread else "") + FOOT); return int(s.failed)
    def entry(s):
        g = s.sig; late = s.done() - g["t0"]; a, b = s.legs(); at = R.hhmm(g["t0"] + 1)
        if late > R.LATE_OK:
            s.out(s.day, "entry", s.T + "SIGNAL MISSED: the BUY signal came at %s, %d minutes ago. Too late, do not chase it.\n%s\n%s\nIf you did buy at that time, I will still tell you when to close." % (at, late, a, b) + FOOT); return
        pa = pb = ""; tot = ""
        try:
            q = s.quote(); x, y = (q[u].get("ask") or q[u].get("ltp") for u in ("SENSEX", "NIFTY"))
            if x: pa = "\n    price about %.1f" % x
            if y: pb = "\n    price about %.1f" % y
            if x and y: tot = "\nMoney needed: about Rs %s for the full set" % money(x * 60 + y * 130)
        except DataError as e: tot = "\nPrices not available (%s), check your screen." % e
        s.out(s.day, "entry", s.T + "SIGNAL at %s: BUY BOTH together\n%s%s\n%s%s%s\nClose both: when the full set is Rs 6,000 in profit, or at 15:15. I will tell you.\n%sReason: Nifty put %.0f points cheap (needs 30)." % (at, a, pa, b, pb, tot, "This message is %d minutes late.\n" % late if late > 1 else "", g["cheap"]) + FOOT)
    def prices(s, m):
        """both legs at finished minute m: traded in the last five minutes, else the middle of the live bid and ask (only for the newest minute)"""
        v = [R.recent(s.leg[u], m) for u in ("SENSEX", "NIFTY")]
        if None in v and m >= s.done() - 1:
            q = s.quote()
            for i, u in enumerate(("SENSEX", "NIFTY")):
                if v[i] is None and q[u].get("bid") and q[u].get("ask"): v[i] = (q[u]["bid"] + q[u]["ask"]) / 2
        return v
    def follow(s):
        g = s.sig; t = g["t0"] + 1; cost = None; seen = t; fails = 0; kc, kp = g["kc"], g["kp"]; a, b = s.legs(); last = None
        while True:
            s.until(min(max(seen + 2, s.done() + 1), R.EXIT))
            if s.done() < seen + 1 and s.done() < R.EXIT - 1: s.until(seen + 2)
            d = min(s.done(), R.EXIT - 1)
            try:
                s.leg = {"SENSEX": s.bars("SENSEX", "ce", kc, d), "NIFTY": s.bars("NIFTY", "pe", kp, d)}
                if cost is None:
                    n, _ = s.spot("NIFTY", t); F = s.forward(n, t) if n else None; c = R.recent(s.leg["SENSEX"], t); p = R.put_cost(kp, F, R.recent(s.bars("NIFTY", "ce", kp, t), t), R.recent(s.leg["NIFTY"], t))
                    if not c or not p: raise DataError("entry prices are missing")
                    cost = s.cost = (c, p)
                for m in range(seen + 1, d + 1):
                    x, y = s.prices(m); seen = m
                    if not x or not y: continue
                    v = R.net(*cost, x, y); last = (m, v, x, y)
                    if v >= R.TARGET and m < R.EXIT: return s.close("target", cost, last)
                fails = 0
            except DataError as e:
                fails += 1; show("data problem", fails, e)
                if fails == 5: s.out(s.day, "blind", s.T + "WARNING: option prices are not coming (%s). Please watch the profit yourself: close both at Rs 6,000 profit for the full set, or at 15:15." % e)
            if s.done() >= R.EXIT - 1: return s.close("time", cost, last)
            s.sleep(1 if fails == 0 else 20)
    def close(s, why, cost, last):
        if why == "time": s.until(R.EXIT, 1)
        a, b = s.legs(); res = "Prices not available, check your screen."
        if cost and last:
            x, y, v, when = last[2], last[3], last[1], "at " + R.hhmm(last[0] + 1)
            try:
                q = s.quote(); i, j = (q[u].get("bid") or q[u].get("ltp") for u in ("SENSEX", "NIFTY"))
                if i and j: x, y, when = i, j, "now"; v = R.net(*cost, x, y)
            except DataError: pass
            res = "Sensex call %.1f -> %.1f\nNifty put %.1f -> %.1f\nFull set %s: about %s after charges." % (cost[0], x, cost[1], y, when, signed(v))
            if why == "target": res += "\n(It was %s at %s.)" % (signed(last[1]), R.hhmm(last[0] + 1))
        late = s.done() - last[0] if why == "target" else s.done() - (R.EXIT - 1)
        if why == "target" and late > 5: res += "\nThis message is %d minutes late." % late
        s.out(s.day, "close", s.T + "CLOSE BOTH NOW: %s (bought on the %s signal)\n%s\n%s\n%s" % ("the Rs 6,000 profit target is reached" if why == "target" else "it is 15:15", R.hhmm(s.sig["t0"] + 1), a, b, res) + FOOT)


def main():
    return Algo(Dhan(*token()), telegram, Sent(os.path.join(os.environ.get("STATE_DIR", "state"), "nk_hedge_sent.json"))).watch()


if __name__ == "__main__": sys.exit(main())
