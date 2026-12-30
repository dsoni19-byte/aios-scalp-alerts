"""Delta alerts (owner 2026-12-26): NIFTY and BANKNIFTY, sent to the private "delta" Telegram channel. Never places orders.

Runs inside the order-flow recorder, in its own thread; a failure here never touches the recording.
Rule, on closed 5-minute candles of the index future (buy/sell split = the recorder's approximation):
  ENTRY  delta/total is on the same side as the previous candle, at least 3 times as large, and at least 10%;
         buying minus selling of that candle is more than 1000 (BANKNIFTY) or 3000 (NIFTY) on that side (owner 2026-12-30).
         More buying = buy the ATM call (CE); more selling = buy the ATM put (PE). Nearest expiry, strike nearest the index.
  STOP   the future trades at or beyond the low (CE) or high (PE) of that candle.
  EXIT   a later candle's delta/total is 20% or more below its best since entry, or 15:28.
One open trade per index. The morning job hands the open trades to the afternoon job at 12:15 in one encrypted file.
"""
import base64
import bisect
import json
import os
import subprocess
import time

import requests

INDEX = {"NIFTY": 13, "BANKNIFTY": 25}  # Dhan index ids
JUMP, FLOOR, KEEP = 3.0, 0.10, 0.80  # exit at 20% below the best (owner 2026-12-30, after 20/25/30% were compared on stored days)
CANDLE = 5  # minutes (3 was tried on stored days 2026-12-30 and lost more; owner: back to 5)
NET = {"NIFTY": 3000, "BANKNIFTY": 1000}  # an entry needs more than this, buying minus selling, in its candle
FIRST, LAST_ENTRY, CLOSE_OUT = 9 * 60 + 15, 15 * 60 + 20, 15 * 60 + 28
HANDOVER = 12 * 60 + 15  # the morning job decides candles that end by 12:15, the afternoon job the later ones
LATE = 90  # seconds after the candle ends; an older entry is not sent
FOOT = "Test alert: this rule is not proven. No order is placed."


def clock(m):
    return f"{m // 60:02d}:{m % 60:02d}"


def pct(x):
    return f"{100 * x:+.0f}%"


def month(sym):
    """'NIFTY-Jan2027-FUT' -> 'NIFTY Jan future': the same contract name the Order Flow messages show."""
    p = sym.split("-")
    return f"{p[0]} {p[1][:3]} future" if len(p) > 2 else sym


class Index:
    """The rule for one index. Pure logic: no network."""

    def __init__(self, name):
        self.name, self.sym, self.prev, self.trade, self.blocked, self.done = name, None, None, None, 0, []

    def candle(self, end, ratio, net, high, low, clean):
        """A 5-minute candle ending at minute `end`. -> None, ("exit", reason) or ("entry", details)."""
        prev, self.prev = self.prev, ([end, ratio] if clean and ratio is not None else None)
        t = self.trade
        if t:
            if ratio is None or not clean:
                return ("gap", None)
            now = ratio * t["side"]
            if now > KEEP * t["best"]:
                t["best"] = max(t["best"], now)
                return None
            self.blocked = end
            return ("exit", f"minutes {clock(end - CANDLE)}-{clock(end - 1)} delta/total is {pct(ratio)}; best since entry was "
                            f"{pct(t['best'] * t['side'])}, entry was {pct(t['ratio'])}")
        if not self.prev or not prev or prev[0] != end - CANDLE or end <= self.blocked or end > LAST_ENTRY:
            return None
        old = prev[1]
        if old * ratio <= 0 or abs(ratio) < FLOOR or abs(ratio) < JUMP * abs(old) or abs(net) <= NET[self.name]:
            return None
        side = 1 if ratio > 0 else -1
        return ("entry", {"side": side, "best": abs(ratio), "ratio": ratio, "net": net, "old": old, "end": end, "stop": low if side > 0 else high})

    def stopped(self, price):
        t = self.trade
        return bool(t) and (price <= t["stop"] if t["side"] > 0 else price >= t["stop"])

    def dump(self):
        return {"sym": self.sym, "prev": self.prev, "trade": self.trade, "blocked": self.blocked, "done": self.done}

    def load(self, d):
        self.sym, self.prev, self.trade, self.blocked, self.done = d["sym"], d["prev"], d["trade"], d["blocked"], d["done"]


class Watch:
    """Reads the recorder's packets, applies the rule and sends the messages. `quote` and `send` are replaced in tests."""

    def __init__(self, rec, build, quote, send, part):
        self.rec, self.build, self.quote, self.send, self.part = rec, build, quote, send, part
        self.ix = {n: Index(n) for n in INDEX}
        self.pos, self.vol, self.last = 0, {}, {}
        self.end = FIRST + CANDLE if part == "1" else HANDOVER + CANDLE
        self.ready, self.told = part == "1", False

    # ---- reading the recording
    def lost(self, first, last):
        """True when the feed was down at any time in [first, last) minutes, or the recording began after `first`."""
        a, b = clock(first) + ":00", clock(last) + ":00"
        gaps = [(g[0][11:19], g[1][11:19]) for g in self.rec.gaps] + ([(self.rec.down_since[11:19], "24")] if self.rec.down_since else [])
        return any(s < b and e > a for s, e in gaps) or not self.rec.rows or self.rec.rows[0][0][:8] > a

    def bar(self, sym, end):
        """(delta/total, buying minus selling, high, low) of the candle that ends at `end`, from the recorder's own buy/sell split."""
        rows, key = self.rec.rows, lambda r: r[0]
        n = len(rows)
        i = bisect.bisect_left(rows, clock(end - CANDLE - 2), 0, n, key=key)  # two extra minutes so the split starts with a known side
        j = bisect.bisect_left(rows, clock(end), i, n, key=key)
        table = [r for r in self.build([r for r in rows[i:j] if r[1] == sym])[1:] if clock(end - CANDLE) <= r[1] < clock(end)]
        total = sum(r[10] for r in table)
        if not total:
            return None, 0, None, None
        net = sum(r[9] for r in table)
        return net / total, net, max(r[3] for r in table), min(r[4] for r in table)

    def pick(self, name):
        """The current-month future, the same contract the Order Flow messages show."""
        from orderflow_recorder import current_month
        return current_month(self.rec.counts, name)

    # ---- one pass, called every second or two
    def step(self, at):
        minute = at.hour * 60 + at.minute
        rows, n = self.rec.rows, len(self.rec.rows)
        if not self.ready:
            self.pos = n if minute < HANDOVER else self.pos
            return
        if self.part == "1" and self.end > HANDOVER:
            return
        while self.pos < n:
            recv, sym, price, vol = rows[self.pos][:4]
            m = int(recv[:2]) * 60 + int(recv[3:5])
            if m >= self.end and at.hour * 60 + at.minute >= self.end:
                self.close_candle(at)
                if self.part == "1" and self.end > HANDOVER:
                    return
                continue
            self.pos += 1
            traded, self.vol[sym] = vol > self.vol.get(sym, vol), max(vol, self.vol.get(sym, 0))
            self.last[sym] = float(price)
            for x in self.ix.values():
                if traded and x.trade and x.sym == sym and m >= x.trade["end"] and x.stopped(float(price)):
                    x.blocked = self.end
                    self.leave(x, "stop loss: the future crossed " + f"{x.trade['stop']:,.1f}", at)
        if minute >= self.end and at.second >= 2:  # no packet came after the candle ended
            self.close_candle(at)
        if minute >= CLOSE_OUT:
            for x in self.ix.values():
                if x.trade:
                    self.leave(x, "market is about to close", at)
            if not self.told and self.part == "2":
                self.told = True
                self.send(self.summary())

    def close_candle(self, at):
        end, self.end = self.end, self.end + CANDLE
        if end > 15 * 60 + 30:
            return
        for x in self.ix.values():
            x.sym = x.sym or self.pick(x.name)
            ratio, net, high, low = self.bar(x.sym, end)
            what = x.candle(end, ratio, net, high, low, not self.lost(end - CANDLE, end))
            if not what:
                continue
            if what[0] == "exit":
                self.leave(x, what[1], at)
            elif what[0] == "gap":
                if x.trade.get("warned"):
                    continue
                x.trade["warned"] = True
                self.send(f"DELTA {x.name}: data was missing for {clock(end - CANDLE)}-{clock(end)}. Exit could not be checked, "
                          f"please watch your {x.trade['name']} yourself.")
            else:
                self.enter(x, what[1], at)

    # ---- messages
    def enter(self, x, t, at):
        price = self.last.get(x.sym)
        late = at.hour * 3600 + at.minute * 60 + at.second - t["end"] * 60
        if late > LATE or price is None or (price - t["stop"]) * t["side"] <= 0:
            return
        kind = "CE" if t["side"] > 0 else "PE"
        q = self.quote(x.name, kind, None, None)
        t.update(strike=q and q["strike"], expiry=q and q["expiry"], paid=q and q["price"], kind=kind)
        t["name"] = f"{x.name} {q['strike']:.0f} {kind}" if q else f"{x.name} ATM {kind}"
        x.trade = t
        side = "buying" if t["side"] > 0 else "selling"
        times = abs(t["ratio"] / t["old"])
        self.send("\n".join([
            f"DELTA ENTRY - {month(x.sym)}",
            f"BUY {t['name']}" + (f" near {q['price']:,.1f} (expiry {q['expiry']})" if q else " (option price not available now)"),
            f"Strong {side}: delta/total {pct(t['ratio'])}, was {pct(t['old'])} ({'more than 20' if times > 20 else format(times, '.1f')} times)",
            f"Buying minus selling: {t['net']:+,} (limit {NET[x.name]:,})",
            f"Minutes {clock(t['end'] - CANDLE)}-{clock(t['end'] - 1)} (type this in Order Flow to check)",
            f"STOP: if {x.name} future goes {'below' if t['side'] > 0 else 'above'} {t['stop']:,.1f} (now {price:,.1f})",
            f"EXIT message comes when a later {CANDLE}-minute candle is 20% or more below the best one, or at the stop.", FOOT]))

    def leave(self, x, why, at):
        t, x.trade = x.trade, None
        q = self.quote(x.name, t["kind"], t["strike"], t["expiry"]) if t["strike"] else None
        gain = q["price"] - t["paid"] if q and t["paid"] else None
        x.done.append([t["name"], gain])
        line = (f"Now near {q['price']:,.1f}, entry was {t['paid']:,.1f}: {gain:+,.1f} points" if gain is not None
                else "Option price not available now.")
        self.send(f"DELTA EXIT - {month(x.sym)}\nSELL {t['name']}\nReason: {why}\n{line}\n{FOOT}")

    def summary(self):
        out = ["DELTA - today's alerts"]
        for x in self.ix.values():
            got = [g for _, g in x.done if g is not None]
            out.append(f"{x.name}: {len(x.done)} trade(s)" + (f", {sum(g > 0 for g in got)} up, total {sum(got):+,.1f} points before costs" if got else "")
                       + (f" ({len(x.done) - len(got)} without a price)" if len(got) < len(x.done) else ""))
        return "\n".join(out + [FOOT])


# ---- live parts: option price, Telegram, hand-over
WHY = []  # reasons of the last refused Dhan requests (status and error code only, never the token)


def reason(r):
    try:
        j = r.json()
        d = j.get("data")
        return f"HTTP {r.status_code} {j.get('errorCode') or ''} {','.join(map(str, d)) if isinstance(d, dict) and len(d) < 5 else ''}".strip()
    except (ValueError, AttributeError):
        return f"HTTP {r.status_code}"


def dhan(path, body, token, tries=3):
    for k in range(tries):
        try:
            tok, cid = token(k > 0)
            r = requests.post("https://api.dhan.co/v2" + path, json=body, timeout=6,
                              headers={"access-token": tok, "client-id": cid, "Content-Type": "application/json", "Accept": "application/json"})
            if r.ok and r.json().get("data"):
                return r.json()["data"]
            WHY.append(reason(r))
        except (requests.RequestException, ValueError, OSError) as e:
            WHY.append(type(e).__name__)
        print(f"dhan {path} refused: {WHY[-1]}", flush=True)
        time.sleep(3.1)  # Dhan allows one option-chain request in 3 seconds
    return None


def quoter(token, day):
    expiry = {}

    def quote(name, kind, strike, exp):
        """Price of the ATM (strike=None) or a given option. None when Dhan does not answer; the message then says so."""
        base = {"UnderlyingScrip": INDEX[name], "UnderlyingSeg": "IDX_I"}
        if not exp:
            if name not in expiry:
                expiry[name] = min((e for e in dhan("/optionchain/expirylist", base, token) or [] if e >= day), default=None)
            exp = expiry[name]
            if not exp:
                del expiry[name]
                return None
        data = dhan("/optionchain", {**base, "Expiry": exp}, token)
        if not data:
            return None
        chain = {float(k): v for k, v in data["oc"].items()}
        strike = strike or min(chain, key=lambda k: abs(k - float(data["last_price"])))
        price = float(((chain.get(strike) or {}).get(kind.lower()) or {}).get("last_price") or 0)
        return {"strike": strike, "expiry": exp, "price": price} if price > 0 else None
    return quote


def sender(log, alert):
    bot, chat = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(), os.environ.get("DELTA_CHAT_ID", "").strip()

    def send(text):
        for k in range(3):
            try:
                r = requests.post(f"https://api.telegram.org/bot{bot}/sendMessage", timeout=10, data={"chat_id": chat, "text": text})
                if r.ok and r.json().get("ok"):
                    return True
                log(f"delta message HTTP {r.status_code}")
            except Exception as e:  # noqa: BLE001 - never print the URL, it carries the bot token
                log(f"delta message {type(e).__name__}")
            time.sleep(2 * (k + 1))
        alert("Delta alert NOT delivered: " + text.split("\n")[0])
        return False
    return send


def hand_over(watch, day, fernet, log):
    body = fernet().encrypt(json.dumps({n: x.dump() for n, x in watch.ix.items()}).encode())
    repo = os.environ.get("GITHUB_REPOSITORY", "dsoni19-byte/aios-scalp-alerts")
    out = subprocess.run(["gh", "api", "-X", "PUT", f"repos/{repo}/contents/data/orderflow/{day}/delta_state.json.enc", "--input", "-"],
                         input=json.dumps({"message": f"delta alerts: {day} noon hand-over", "content": base64.b64encode(body).decode()}),
                         capture_output=True, text=True, timeout=30, env={**os.environ, "GH_TOKEN": os.environ.get("REPO_TOKEN", "")})
    log(f"delta hand-over saved rc={out.returncode}")
    return out.returncode == 0


def run(rec, stop, R):
    """Thread body. R = the orderflow_recorder module (its clock, token, encryption, log and alert are reused)."""
    if not os.environ.get("DELTA_CHAT_ID") or not os.environ.get("TELEGRAM_BOT_TOKEN"):
        return
    def token(again):
        if again:  # the keeper may have renewed the token since this job started
            R.refetch_token_file()
        return R.dhan_token()

    w = Watch(rec, R.build_orderflow, quoter(token, rec.day), sender(R.log, R.alert), rec.part)
    saved, tries, bad = False, 0, 0
    while not stop.is_set() and R.now() < rec.end_at:
        try:
            at = R.now()
            minute = at.hour * 60 + at.minute
            if not w.ready and minute >= HANDOVER:
                data = state_of(rec.day, R)
                if data:
                    for n, x in w.ix.items():
                        x.load(data[n])
                    w.ready = True
                elif minute >= HANDOVER + 5:  # start fresh rather than stay silent all afternoon
                    w.ready = True
                    w.send("DELTA: the morning's open trades could not be read. If you hold one, please manage its exit yourself.")
            w.step(at)
            if rec.part == "1" and w.end > HANDOVER and not saved and tries < 5:
                tries += 1
                saved = hand_over(w, rec.day, R.fernet, R.log)
            bad = 0
        except Exception as e:  # noqa: BLE001
            bad += 1
            R.log(f"delta alerts: {type(e).__name__}")
            if bad == 20:
                R.alert("Delta alerts have stopped working today (repeated errors). The recording continues.")
        stop.wait(1.5)


def state_of(day, R):
    out = subprocess.run(["gh", "api", "-H", "Accept: application/vnd.github.raw",
                          f"repos/{os.environ.get('GITHUB_REPOSITORY', 'dsoni19-byte/aios-scalp-alerts')}/contents/data/orderflow/{day}/delta_state.json.enc"],
                         capture_output=True, timeout=30, env={**os.environ, "GH_TOKEN": os.environ.get("REPO_TOKEN", "")})
    return json.loads(R.fernet().decrypt(out.stdout.strip())) if out.returncode == 0 else None


def self_test():
    """Started by hand (delta-test workflow): one message with the present ATM prices. Proves the channel and the price link."""
    import orderflow_recorder as R
    quote = quoter(lambda again: R.dhan_token(), R.now().strftime("%Y-%m-%d"))
    lines, ok = ["DELTA test message - the channel is connected."], True
    for name in INDEX:
        for kind in ("CE", "PE"):
            q = quote(name, kind, None, None)
            ok = ok and bool(q)
            lines.append(f"{name} ATM {kind}: " + (f"{q['strike']:.0f}, last price {q['price']:,.1f}, expiry {q['expiry']}" if q else "price NOT available"))
            time.sleep(3.2)
    if not ok:  # readable without signing in; nothing goes to the public channel
        chain = " | ".join(sorted(set(WHY)))
        WHY.clear()
        other = dhan("/marketfeed/ltp", {"IDX_I": list(INDEX.values())}, lambda again: R.dhan_token(), tries=2)  # is only the option chain down?
        print(f"::error::option price failed: {chain}; index price service: {'works' if other else ' | '.join(WHY)}")
        raise SystemExit(1)
    sent = sender(R.log, lambda text: None)("\n".join(lines))
    print("prices ok:", ok, "| message sent:", sent)
    raise SystemExit(0 if ok and sent else 1)


if __name__ == "__main__":
    self_test()
