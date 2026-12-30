"""Order-flow recorder: records the Dhan live feed (Full packets) for index FUTURES during market hours, in the cloud.

Why futures: an index has no traded volume; BANKNIFTY / NIFTY / SENSEX futures do.  Dhan's API has NO historical
order-flow endpoint (checked 2026-11-30 in docs.dhanhq.co/docs-export.md), so the only way to get order flow is to
record it live from today onward.

What is stored per packet (one CSV row): receive time, instrument, LTP, LTQ, LTT, volume (cumulative), ATP, OI,
total buy / sell quantity (pending orders in the book, NOT executed trades), best 5 bid/ask price+qty+orders.
At the end of the run a 1-minute order-flow table is derived from it (see build_orderflow): traded quantity per
packet = increase of cumulative volume, classified BUY if the trade price >= previous best ask, SELL if <= previous
best bid, otherwise by the tick rule (up = buy, down = sell, unchanged = previous side).  This is an APPROXIMATION:
the feed is a stream of snapshots, not every single exchange trade; the classification method is stated in the
output so it is never mistaken for exchange-reported aggressor data.

Gaps: every disconnect / reconnect is written to the gaps file with start and end time, so a missing stretch is
always visible and never silently treated as "no trading".

Files (all Fernet-encrypted with TOKEN_ENC_KEY before they are committed, because the repository is public and
exchange data must not be redistributed):
  data/orderflow/<date>/part<N>_ticks.csv.gz.enc       raw packets
  data/orderflow/<date>/part<N>_orderflow_1min.csv.gz.enc  derived 1-minute buy/sell volume, delta, POC
  data/orderflow/<date>/part<N>_gaps.json.enc          instruments, connection log, gaps, counts
Desktop: python orderflow_decrypt.py <date>  (needs TOKEN_ENC_KEY in the environment).

Env: DHAN_CLIENT_ID, TOKEN_ENC_KEY, state/token.enc (fetched by the workflow), GH_TOKEN (keeper read, to re-fetch
the token after a renewal), PART (1 or 2), FORCE=1 (ignore clock, testing), MINUTES (with FORCE: record N minutes),
TELEGRAM_BOT_TOKEN + ORDERFLOW_CHAT_ID (all messages of this recorder), HANDOFF_DISPATCH=1 (part 1 starts part 2).
"""
import csv
import datetime as dt
import gzip
import io
import json
import os
import re
import struct
import subprocess
import sys
import threading
import time
from zoneinfo import ZoneInfo

import requests
import websocket  # websocket-client

IST = ZoneInfo("Asia/Kolkata")
SCRIP_URL = "https://images.dhan.co/api-data/api-scrip-master.csv"
FEED_URL = "wss://api-feed.dhan.co/?version=2&token={tok}&clientId={cid}&authType=2"
SEG_NAME = {"NSE": "NSE_FNO", "BSE": "BSE_FNO"}
SEG_CODE = {2: "NSE_FNO", 8: "BSE_FNO"}  # Dhan annexure exchange-segment codes
UNDERLYINGS = (("BANKNIFTY", "NSE"), ("NIFTY", "NSE"), ("SENSEX", "BSE"))
HOLIDAYS = {"2026-12-25",
            "2027-01-26", "2027-03-10", "2027-03-22", "2027-03-26", "2027-04-14", "2027-04-15", "2027-04-19", "2027-05-17", "2027-06-16", "2027-10-29"}  # NSE 2026 list remainder; add the 2027 list in December (same as the other cloud alerts)
# part 1 records 09:08 -> 12:20, part 2 12:10 -> 15:47 (10-minute overlap so the hand-over leaves no hole)
# end moved 15:32 -> 15:42 on 2026-12-03 (owner yes): Dhan futures candles that day show volume 15:30-15:39
# end moved 15:42 -> 15:47 on 2026-12-07: index derivatives trade to 15:45 from that day (CAS change, broker notices)
WINDOWS = {"1": ((9, 8), (12, 20)), "2": ((12, 10), (15, 47))}
HANDOFF_AT = (12, 5)
OPEN_SEND_AT = (9, 18)  # both opening minutes (09:15, 09:16) are complete
OPEN_MINUTES = ("09:15", "09:16")
EACH_MINUTES = tuple(f"09:{m}" for m in range(17, 26))  # one message per minute, 09:17..09:25, each just after it ends (owner 2026-12-16)
OUT_ROOT = os.environ.get("OUT_DIR", "data/orderflow")

TICK_COLS = ["recv_ist", "segment", "security_id", "symbol", "ltp", "ltq", "ltt_raw_utc", "atp", "volume", "total_sell_qty",
             "total_buy_qty", "oi", "day_open", "day_high", "day_low"] + \
            [f"{s}{k}{i}" for i in range(1, 6) for s in ("bid", "ask") for k in ("_px", "_qty", "_ord")]


def log(m):
    print(dt.datetime.now(IST).strftime("%H:%M:%S"), m, flush=True)


def now():
    return dt.datetime.now(IST)


def fernet():
    from cryptography.fernet import Fernet
    return Fernet(os.environ["TOKEN_ENC_KEY"].strip().encode())


def refetch_token_file():
    """After the keeper renews the Dhan token the old one dies; pull the current encrypted token again."""
    if not os.environ.get("GH_TOKEN"):
        return False
    try:
        out = subprocess.run(["gh", "api", "-H", "Accept: application/vnd.github.raw",
                              "repos/dsoni19-byte/dhan-token-keeper/contents/state/token.enc"],
                             capture_output=True, timeout=60)
        if out.returncode == 0 and out.stdout:
            open(os.path.join("state", "token.enc"), "wb").write(out.stdout)
            return True
    except Exception as e:  # noqa: BLE001 - logged, caller retries
        log(f"token re-fetch failed: {type(e).__name__}")
    return False


def dhan_token():
    tok = os.environ.get("DHAN_TOKEN", "").strip()
    if not tok:
        tok = fernet().decrypt(open(os.path.join("state", "token.enc"), "rb").read()).decode().strip()
    try:  # the client id is inside the token (same method as scalp_trap_alert.py); the repo has no DHAN_CLIENT_ID secret
        import base64
        p = tok.split(".")[1]
        cid = str(json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4))).get("dhanClientId") or "")
    except Exception:  # noqa: BLE001
        cid = ""
    return tok, cid or os.environ.get("DHAN_CLIENT_ID", "").strip()


def resolve_futures(today):
    """Near-month and next-month index futures from the Dhan scrip master (fails loudly if not found)."""
    for k in range(5):  # INC-20261225-118: one dropped connection here lost the whole recording
        try:
            r = requests.get(SCRIP_URL, timeout=60)
            r.raise_for_status()
            break
        except requests.RequestException as e:
            log(f"scrip master try {k + 1} failed: {type(e).__name__}")
            if k == 4:
                raise
            time.sleep(5 * (k + 1))
    rows = csv.DictReader(io.StringIO(r.content.decode("utf-8", "replace")))
    cands = {}
    for row in rows:
        if row.get("SEM_INSTRUMENT_NAME") != "FUTIDX" or row.get("SEM_SEGMENT") != "D":
            continue
        sym = row.get("SEM_TRADING_SYMBOL") or ""
        und = sym.split("-")[0]
        exch = row.get("SEM_EXM_EXCH_ID")
        if (und, exch) not in UNDERLYINGS:
            continue
        exp = (row.get("SEM_EXPIRY_DATE") or "")[:10]
        if exp < today:
            continue
        cands.setdefault(und, []).append((exp, row["SEM_SMST_SECURITY_ID"], sym, SEG_NAME[exch]))
    picked = []
    for und, exch in UNDERLYINGS:
        lst = sorted(cands.get(und, []))
        if not lst:
            raise SystemExit(f"no future found for {und} in the scrip master")
        picked += lst[:2]  # near + next month (roll safety on expiry week)
    return [{"expiry": e, "security_id": s, "symbol": y, "segment": g} for e, s, y, g in picked]


def parse_full(b):
    """Full packet (code 8), little-endian, layout from docs.dhanhq.co Live Market Feed."""
    if len(b) < 162:
        return None
    ltp, ltq, ltt, atp, vol, tsell, tbuy, oi = struct.unpack_from("<fhifiiii", b, 8)
    d_open, _d_close, d_high, d_low = struct.unpack_from("<ffff", b, 46)
    depth = []
    for i in range(5):
        bq, aq, bo, ao, bp, ap = struct.unpack_from("<iihhff", b, 62 + 20 * i)
        depth.append((bp, bq, bo, ap, aq, ao))
    return ltp, ltq, ltt, atp, vol, tsell, tbuy, oi, d_open, d_high, d_low, depth


PACKET_SIZE = {1: 16, 2: 16, 4: 50, 5: 12, 6: 16, 7: 8, 8: 162, 50: 10}  # by feed response code (docs annexure)
STABLE_SECONDS = 30  # a connection counts as healthy (backoff resets) only after this long with data flowing
STALL_SECONDS = 120 # connected but silent this long during the window = treat as dead and reconnect


class Recorder:
    def __init__(self, instruments, part, end_at, raw_path):
        self.ins = {(i["segment"], str(i["security_id"])): i for i in instruments}
        self.part, self.end_at = part, end_at
        self.day = now().strftime("%Y-%m-%d")
        self.raw = gzip.open(raw_path, "wt", newline="")   # runner workspace only; encrypted copy is what gets committed
        self.writer = csv.writer(self.raw)
        self.writer.writerow(TICK_COLS)
        self.rows = []        # slim copy for the order-flow build: (recv, symbol, ltp, volume, bid1, ask1)
        self.n = 0
        self.last_data = time.monotonic()
        self.counts = {i["symbol"]: 0 for i in instruments}
        self.events = []      # connection log
        self.gaps = []        # [start, end, reason]
        self.down_since = None
        self.handed_off = False
        self.open_tries, self.open_done, self.open_last = 0, False, 0.0  # 09:18 opening-2-minute message (owner 2026-12-15)
        self.each_i, self.each_tries, self.each_last = 0, 0, 0.0  # per-minute messages
        self.sig_done, self.sig_tries, self.sig_last = False, 0, 0.0  # 09:17 practice setup to ALGO (owner 2026-12-16)

    def on_packet(self, b):
        code = b[0]
        if code == 50:
            reason = struct.unpack_from("<h", b, 8)[0] if len(b) >= 10 else -1
            self.events.append([now().isoformat(timespec="seconds"), f"server disconnect code {reason}"])
            return reason
        if code != 8:
            return None
        seg = SEG_CODE.get(b[3])
        sid = str(struct.unpack_from("<i", b, 4)[0])
        info = self.ins.get((seg, sid))
        p = parse_full(b)
        if not info or not p:
            return None
        ltp, ltq, ltt, atp, vol, tsell, tbuy, oi, d_open, d_high, d_low, depth = p
        # LTT epoch convention UNRESOLVED (2026-11-30 test: rendered as UTC it read 10:09:59 for the last close packet,
        # i.e. 15:39:59 IST if true epoch). Stored as the raw epoch rendered in UTC, column ltt_raw_utc; receive time is the clock.
        ltt_s = dt.datetime.fromtimestamp(ltt, dt.timezone.utc).strftime("%H:%M:%S") if ltt > 0 else ""
        row = [now().strftime("%H:%M:%S.%f")[:-3], seg, sid, info["symbol"], round(ltp, 2), ltq, ltt_s, round(atp, 2),
               vol, tsell, tbuy, oi, round(d_open, 2), round(d_high, 2), round(d_low, 2)]
        for bp, bq, bo, ap, aq, ao in depth:
            row += [round(bp, 2), bq, bo, round(ap, 2), aq, ao]
        self.writer.writerow(row)
        self.rows.append((row[0], info["symbol"], row[4], vol, row[15], row[18]))
        self.counts[info["symbol"]] += 1
        self.n += 1
        self.last_data = time.monotonic()
        return None

    def run(self):
        backoff = 2
        while now() < self.end_at:
            self.maybe_handoff()
            try:
                # 2 Dec: the keeper renewed the token 12 s after this job fetched it, so Dhan rejected the old one (INC-20261207-84)
                refetch_token_file()
                tok, cid = dhan_token()
                log(f"credentials: client_id length {len(cid)} digits={cid.isdigit()}, token length {len(tok)}")
                # 2026-11-30 test: query string alone was refused "HTTP 400 Client-id is missing"; send headers too
                ws = websocket.create_connection(FEED_URL.format(tok=tok, cid=cid), timeout=30,
                                                 header=[f"client-id: {cid}", f"access-token: {tok}"])
                lst = [{"ExchangeSegment": i["segment"], "SecurityId": str(i["security_id"])} for i in self.ins.values()]
                ws.send(json.dumps({"RequestCode": 21, "InstrumentCount": len(lst), "InstrumentList": lst}))
                self.events.append([now().isoformat(timespec="seconds"), "connected + subscribed full packets"])
                if self.down_since:
                    self.gaps.append([self.down_since, now().isoformat(timespec="seconds"), "disconnected"])
                    self.down_since = None
                log(f"connected; {len(lst)} instruments")
                # 2026-12-02 (INC-20261202-69): the wait is NOT reset on connect any more; a server that closes right after
                # subscribe made 77 reconnects in 10 min and Dhan answered HTTP 429 per IP (09:15-09:16 lost). It resets only
                # after STABLE_SECONDS of real data on this connection.
                ws.settimeout(5)
                self.last_data = time.monotonic()
                connected_at, stable = time.monotonic(), False
                while now() < self.end_at:
                    self.maybe_handoff()
                    if time.monotonic() - self.last_data > STALL_SECONDS:
                        raise ConnectionError(f"no data for {STALL_SECONDS}s")
                    if not stable and self.n > 0 and time.monotonic() - connected_at >= STABLE_SECONDS \
                            and self.last_data >= connected_at:
                        stable, backoff = True, 2
                    try:
                        msg = ws.recv()
                    except websocket.WebSocketTimeoutException:
                        continue
                    except websocket.WebSocketConnectionClosedException:
                        # keep what is known about the close: how long the connection lived and the last server status
                        self.events.append([now().isoformat(timespec="seconds"),
                                            f"server closed after {time.monotonic() - connected_at:.1f}s, status="
                                            f"{getattr(ws, 'status', None)}"])
                        raise
                    if isinstance(msg, str):  # a text frame from the server (error text) is evidence, keep it
                        self.events.append([now().isoformat(timespec="seconds"), f"server text: {msg[:150]}"])
                    if isinstance(msg, (bytes, bytearray)):
                        # a frame may carry several packets back to back; size from the response code
                        # (header bytes 1-2 as fallback for an unknown code)
                        off = 0
                        while off + 8 <= len(msg):
                            ln = PACKET_SIZE.get(msg[off]) or struct.unpack_from("<h", msg, off + 1)[0]
                            ln = ln if ln >= 8 else len(msg) - off
                            reason = self.on_packet(msg[off:off + ln])
                            if reason in (807, 808, 809):
                                refetch_token_file()
                                raise ConnectionError(f"token rejected ({reason})")
                            off += ln
                ws.send(json.dumps({"RequestCode": 12}))
                ws.close()
            except Exception as e:  # noqa: BLE001 - every failure is logged as a gap, then retried
                if not self.down_since:
                    self.down_since = now().isoformat(timespec="seconds")
                detail = ""
                if isinstance(e, websocket.WebSocketBadStatusException):  # handshake refused: status + body, never the URL
                    body = (getattr(e, "resp_body", b"") or b"")[:200]
                    detail = f" HTTP {getattr(e, 'status_code', '?')} {body.decode('utf-8', 'replace') if isinstance(body, bytes) else body}"
                self.events.append([now().isoformat(timespec="seconds"), f"error {type(e).__name__}{detail}"])
                if "429" in detail:  # IP rate limit: hammering makes it last longer
                    backoff = max(backoff, 60)
                log(f"feed error {type(e).__name__}{detail}; retry in {backoff}s")
                if backoff >= 30:
                    refetch_token_file()
                time.sleep(backoff)
                backoff = min(backoff * 2, 120)
        if self.down_since:
            self.gaps.append([self.down_since, now().isoformat(timespec="seconds"), "disconnected until end of window"])
        self.raw.close()

    def maybe_open_send(self):
        """Part 1 only: at 09:18 post the first-2-minute (09:15+09:16) total buy/sell to the private Order Flow channel.
        Never lets a failure touch the recording; up to 3 attempts, 30 s apart."""
        if self.part != "1" or self.open_done or self.open_tries >= 3 or os.environ.get("FORCE") == "1":
            return
        if (now().hour, now().minute) < OPEN_SEND_AT or time.monotonic() - self.open_last < 30:
            return
        self.open_tries += 1
        self.open_last = time.monotonic()
        try:
            ok = send_open_message(self.day, build_orderflow(self.rows))
        except Exception as e:  # noqa: BLE001
            log(f"opening message failed: {type(e).__name__}")
            ok = False
        self.open_done = ok
        self.events.append([now().isoformat(timespec="seconds"), f"opening message try {self.open_tries} ok={ok}"])
        if not ok and self.open_tries >= 3:  # cloud-side watch: the owner's PC may be off, so a failed send must announce itself
            alert(f"Order Flow opening message {self.day}: NOT delivered after 3 tries. Check the part 1 run log.")

    def maybe_minute_send(self):
        """Part 1 only: after each minute 09:17..09:25 ends, post its total buy/sell. Up to 3 tries, 10 s apart; never
        lets a failure touch the recording."""
        if self.part != "1" or self.each_i >= len(EACH_MINUTES) or os.environ.get("FORCE") == "1":
            return
        minute = EACH_MINUTES[self.each_i]
        hh, mm = int(minute[:2]), int(minute[3:])
        if (now().hour, now().minute, now().second) < (hh, mm + 1, 5) or time.monotonic() - self.each_last < 10:
            return
        self.each_tries += 1
        self.each_last = time.monotonic()
        try:
            ok = send_order_text(flow_text(self.day, build_orderflow(self.rows), [minute]))
        except Exception as e:  # noqa: BLE001
            log(f"minute message {minute} failed: {type(e).__name__}")
            ok = False
        self.events.append([now().isoformat(timespec="seconds"), f"minute message {minute} try {self.each_tries} ok={ok}"])
        if ok or self.each_tries >= 3:
            if not ok:
                alert(f"Order Flow {minute} message {self.day}: NOT delivered after 3 tries.")
            self.each_i, self.each_tries, self.each_last = self.each_i + 1, 0, 0.0

    def maybe_setup_send(self):
        """Part 1 only: just after 09:17 starts, post the 09:17 practice setup to the ALGO channel (every day, also
        'no trade'). Never sends a stale signal after 09:20; never lets a failure touch the recording."""
        if self.part != "1" or self.sig_done or os.environ.get("FORCE") == "1":
            return
        hms = (now().hour, now().minute, now().second)
        if hms < (9, 17, 3) or time.monotonic() - self.sig_last < 5:
            return
        self.sig_last = time.monotonic()
        try:
            if hms >= (9, 20, 0):
                self.sig_done = True
                if hms < (9, 30, 0):
                    alert(f"9:17 setup {self.day}: NOT sent to ALGO in time.")
                return
            from setup_signal import signal_text
            gap = any(g[1][11:19] > "09:15:00" and g[0][11:19] < "09:17:00" for g in self.gaps) or \
                bool(self.down_since and self.down_since[11:19] < "09:17:00")
            text = signal_text(self.day, build_orderflow(self.rows), gap)
            if text is None:  # no 09:17 trade yet
                return
            self.sig_tries += 1
            ok = send_algo_text(text)
            self.sig_done = ok or self.sig_tries >= 3
            self.events.append([now().isoformat(timespec="seconds"), f"9:17 setup try {self.sig_tries} ok={ok}"])
            if not ok and self.sig_done:
                alert(f"9:17 setup {self.day}: NOT delivered to ALGO after 3 tries.")
        except Exception as e:  # noqa: BLE001
            log(f"9:17 setup failed: {type(e).__name__}")

    def maybe_handoff(self):
        self.maybe_setup_send()
        self.maybe_open_send()
        self.maybe_minute_send()
        if self.part != "1" or self.handed_off or os.environ.get("HANDOFF_DISPATCH") != "1":
            return
        if (now().hour, now().minute) >= HANDOFF_AT:
            self.handed_off = True
            r = subprocess.run(["gh", "workflow", "run", "orderflow-recorder.yml", "-f", "part=2"],
                               capture_output=True, text=True, env={**os.environ, "GH_TOKEN": os.environ.get("REPO_TOKEN", "")})
            self.events.append([now().isoformat(timespec="seconds"), f"part 2 dispatch rc={r.returncode}"])
            log(f"part 2 dispatched rc={r.returncode} {r.stderr.strip()[:200]}")
            if r.returncode != 0:
                alert(f"Order-flow recorder: could not start the afternoon part ({r.stderr.strip()[:150]}). "
                      "Afternoon data will be missing unless it is started by hand.")


def build_orderflow(rows):
    """1-minute buy/sell traded volume, delta and point of control per symbol (approximation, see module doc)."""
    state, bars = {}, {}
    for recv, sym, ltp, vol, bid1, ask1 in rows:
        ltp, vol, bid1, ask1 = float(ltp), int(vol), float(bid1), float(ask1)
        minute = recv[:5]  # receive time (IST); LTT interpretation is checked on the first live run before relying on it
        st = state.get(sym)
        if st is None:
            state[sym] = {"vol": vol, "ltp": ltp, "bid": bid1, "ask": ask1, "side": 0}
            continue
        traded = vol - st["vol"]
        if traded > 0:
            if st["ask"] > 0 and ltp >= st["ask"]:
                side = 1
            elif st["bid"] > 0 and ltp <= st["bid"]:
                side = -1
            elif ltp > st["ltp"]:
                side = 1
            elif ltp < st["ltp"]:
                side = -1
            else:
                side = st["side"]
            b = bars.setdefault((sym, minute), {"buy": 0, "sell": 0, "unk": 0, "px": {}, "o": ltp, "h": ltp, "l": ltp, "c": ltp})
            b["buy" if side > 0 else "sell" if side < 0 else "unk"] += traded
            b["px"][ltp] = b["px"].get(ltp, 0) + traded
            b["h"], b["l"], b["c"] = max(b["h"], ltp), min(b["l"], ltp), ltp
            st["side"] = side
        if vol >= st["vol"]:
            st["vol"] = vol
        st["ltp"], st["bid"], st["ask"] = ltp, bid1, ask1
    out = [["symbol", "minute_ist", "open", "high", "low", "close", "buy_vol", "sell_vol", "unclassified_vol", "delta",
            "total_vol", "poc_price", "method"]]
    for (sym, minute), b in sorted(bars.items()):
        poc = max(b["px"].items(), key=lambda kv: kv[1])[0] if b["px"] else ""
        out.append([sym, minute, b["o"], b["h"], b["l"], b["c"], b["buy"], b["sell"], b["unk"], b["buy"] - b["sell"],
                    b["buy"] + b["sell"] + b["unk"], poc, "quote+tick rule on feed snapshots (approx.)"])
    return out


def current_month(symbols, und):
    """The current-month future of `und`: the earliest expiry among the recorded contracts, until it expires (owner 2026-12-30).
    The one choice for Delta alerts, Order Flow messages and the day PDF; expired contracts are never recorded.
    Before, each program chose by volume for itself, so in expiry week they showed different months."""
    mine = {s for s in symbols if s.split("-")[0] == und}
    return min(mine, key=lambda s: dt.datetime.strptime(s.split("-")[1], "%b%Y")) if mine else None


def month_name(sym):
    """'NIFTY-Jan2027-FUT' -> 'NIFTY Jan future'."""
    p = (sym or "").split("-")
    return f"{p[0]} {p[1][:3]} future" if len(p) > 2 else p[0]


def flow_text(day, table, show, asked=False):
    """Comparison layout (owner 2026-12-16): for each underlying, BUY / SELL / DIFF of each minute in `show`, then the
    running total from 09:15 at the same minutes. A missing minute is stated and its totals are marked incomplete.
    asked=True (on request, owner 2026-12-17): the minutes asked for, then their total line and a line from 09:15."""
    def line(label, buy, sell, mark=""):
        d = buy - sell
        pct = round(100 * abs(d) / (buy + sell)) if buy + sell else 0  # DIFF as % of buy+sell (owner 2026-12-17)
        return f"{label:<5}{buy:>7}{sell:>7}{d:>+8} {'B' if d > 0 else 'S' if d < 0 else '='}{pct:>4}%{mark}"

    out = [f"Order Flow {show[0] if len(show) == 1 else show[0] + '-' + show[-1]} - {day}"]
    for und in ("BANKNIFTY", "NIFTY"):
        sym = current_month({r[0] for r in table[1:]}, und)
        mins = {r[1]: (r[6], r[7]) for r in table[1:] if r[0] == sym}
        one, total, buy, sell, gap = [], [], 0, 0, False
        first, last = 9 * 60 + 15, int(show[-1][:2]) * 60 + int(show[-1][3:])
        for k in range(first, last + 1):
            m = f"{k // 60:02d}:{k % 60:02d}"
            if m in mins:
                buy, sell = buy + mins[m][0], sell + mins[m][1]
            else:
                gap = True
            if m in show:
                one.append(line(m, *mins[m]) if m in mins else f"{m}  DATA MISSING")
                total.append(line(m, buy, sell, " *" if gap else ""))
        head = [month_name(sym) if sym else und, "1 MIN    BUY   SELL    DIFF      %"]
        if asked:  # total of the minutes asked for, then 09:15 to the last of them (owner 2026-12-17)
            got = [mins[m] for m in show if m in mins]
            sums = line(f"{len(show)}MIN", sum(v[0] for v in got), sum(v[1] for v in got), " *" if len(got) < len(show) else "")
            block = head + one + [sums, line("9:15+", buy, sell, " *" if gap else "")]
        else:
            block = head + one + ["TOTAL from 09:15"] + total
        if gap:
            block.append("* incomplete: minute(s) missing")
        out.append("<pre>" + "\n".join(block) + "</pre>")
    out.append("B = more buying, S = more selling")
    return "\n".join(out)


def send_order_text(text):
    bot, chat = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(), os.environ.get("ORDERFLOW_CHAT_ID", "").strip()
    if not bot or not chat or os.environ.get("DRY_RUN") == "1":
        log("ORDER FLOW MESSAGE (not sent): " + text.replace("\n", " | "))
        return os.environ.get("DRY_RUN") == "1"
    r = requests.post(f"https://api.telegram.org/bot{bot}/sendMessage", timeout=10, data={"chat_id": chat, "text": text, "parse_mode": "HTML"})
    ok = bool(r.ok and r.json().get("ok"))
    log(f"order flow message telegram ok={ok} HTTP {r.status_code}")
    return ok


def send_algo_text(text):
    bot, chat = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(), os.environ.get("ALGO_CHAT_ID", "").strip()
    if not bot or not chat or os.environ.get("DRY_RUN") == "1":
        log("ALGO MESSAGE (not sent): " + text.replace("\n", " | "))
        return os.environ.get("DRY_RUN") == "1"
    r = requests.post(f"https://api.telegram.org/bot{bot}/sendMessage", timeout=10, data={"chat_id": chat, "text": text})
    ok = bool(r.ok and r.json().get("ok"))
    log(f"ALGO message telegram ok={ok} HTTP {r.status_code}")
    return ok


def send_open_message(day, table):
    return send_order_text(flow_text(day, table, list(OPEN_MINUTES)))


# On request (owner 2026-12-17): type in the Order Flow channel and the running recorder answers in the usual layout.
#   5                        last 5 complete minutes today
#   15:25-15:29              those minutes today
#   15 10:00                 the 15 minutes up to 10:00 today (09:45-09:59)
#   16/12 15:25-15:29        a recorded past day (dd/mm or yyyy-mm-dd)
# Part 1 listens until LISTEN_HANDOVER, part 2 from then, so only one job reads Telegram.
LISTEN_HANDOVER = "12:15"
MAX_MINUTES = 15  # keeps one reply inside Telegram's message size


def parse_file_request(text, today):
    """'file', 'file 10/12' or 'file 2026-12-10' -> the day (yyyy-mm-dd) whose full-day PDF is wanted; None otherwise."""
    m = re.fullmatch(r"file(?:\s+(\d{4}-\d\d-\d\d|\d{1,2}/\d{1,2}))?\s*[.]?", (text or "").strip().lower())
    if not m:
        return None
    day = m.group(1) or today
    try:
        if "/" in day:  # dd/mm = the latest such date that is not in the future
            d, mo = map(int, day.split("/"))
            date = dt.date(int(today[:4]), mo, d)
            return (date if date.isoformat() <= today else date.replace(year=date.year - 1)).isoformat()
        return dt.date.fromisoformat(day).isoformat()
    except ValueError:
        return None


def parse_request(text, today):
    """(day, count, None) or (day, None, [minutes]); None for anything else, so ordinary messages are ignored."""
    t = (text or "").strip().lower().replace("\U0001f51f", "10")  # Telegram turns some "10" into a keycap picture
    t = re.sub(r"(\d{1,2}/\d{1,2})\s*[.,]", r"\1 ", t).rstrip(". ")  # owner types "15/12. 10:00 10:15"
    m = re.fullmatch(r"(?:of\s*)?(\d{1,2})?", t)
    if m and t:
        return today, min(max(int(m.group(1) or 5), 1), MAX_MINUTES), None
    short = re.fullmatch(r"(?:of\s+)?(?:(\d{4}-\d\d-\d\d|\d{1,2}/\d{1,2})\s+)?(\d{1,2})\s+(\d{1,2}):(\d\d)", t)
    if short:  # "15 10:00" = the 15 minutes up to 10:00, i.e. 09:45-09:59 (owner 2026-12-17)
        end = int(short.group(3)) * 60 + int(short.group(4)) - 1
        first = end - min(max(int(short.group(2)), 1), MAX_MINUTES) + 1
        t = f"{short.group(1) or ''} {first // 60}:{first % 60:02d}-{end // 60}:{end % 60:02d}".strip()
    m = re.fullmatch(r"(?:of\s+)?(?:(\d{4}-\d\d-\d\d|\d{1,2}/\d{1,2})\s+)?(\d{1,2}):(\d\d)(?:\s*(?:-|to)\s*|\s+)(\d{1,2}):(\d\d)", t)
    if not m:
        return None
    day = m.group(1) or today
    try:
        if "/" in day:  # dd/mm = the latest such date that is not in the future
            d, mo = map(int, day.split("/"))
            date = dt.date(int(today[:4]), mo, d)
            day = (date if date.isoformat() <= today else date.replace(year=date.year - 1)).isoformat()
        else:
            dt.date.fromisoformat(day)
    except ValueError:
        return None
    first, last = int(m.group(2)) * 60 + int(m.group(3)), int(m.group(4)) * 60 + int(m.group(5))
    first = max(first, 9 * 60 + 15)
    last = min(last, SESSION[1][0] * 60 + SESSION[1][1], first + MAX_MINUTES - 1)
    if last < first:
        return None
    return day, None, [f"{k // 60:02d}:{k % 60:02d}" for k in range(first, last + 1)]


def merge_tables(morning, afternoon):
    """One day table: morning rows before LISTEN_HANDOVER, afternoon rows from it (they overlap 12:10-12:20)."""
    def num(table):  # saved files give text; the layout adds numbers (past-day requests failed on this, 2026-12-17)
        return [[r[0], r[1], *r[2:6], *(int(float(v)) for v in r[6:11]), *r[11:]] for r in table[1:]]

    return [afternoon[0]] + [r for r in num(morning) if r[1] < LISTEN_HANDOVER] + [r for r in num(afternoon) if r[1] >= LISTEN_HANDOVER]


def saved(day, part, name):
    """A saved file of one day/part, read and decrypted through the API. None when it does not exist."""
    out = subprocess.run(["gh", "api", "-H", "Accept: application/vnd.github.raw",
                          f"repos/{os.environ.get('GITHUB_REPOSITORY', 'dsoni19-byte/aios-scalp-alerts')}"
                          f"/contents/data/orderflow/{day}/part{part}_{name}"],
                         capture_output=True, timeout=30, env={**os.environ, "GH_TOKEN": os.environ.get("REPO_TOKEN", "")})
    if out.returncode != 0:
        return None
    return fernet().decrypt(out.stdout.strip())


def saved_table(day, part):
    data = saved(day, part, "orderflow_1min.csv.gz.enc")
    return None if data is None else list(csv.reader(io.StringIO(gzip.decompress(data).decode())))


def day_gaps(day):
    out = []
    for part in (1, 2):
        data = saved(day, part, "gaps.json.enc")
        out += json.loads(data).get("gaps", []) if data else []
    return out


def request_reply(rec, request, at, cache):
    """Reply text for a parsed request: today from the minutes held, a past day from its saved files."""
    day, count, show = request
    if count is not None:  # last `count` COMPLETE minutes
        end = min(at.hour * 60 + at.minute - 1, SESSION[1][0] * 60 + SESSION[1][1])
        if end < 9 * 60 + 15:
            return "Order Flow: no complete minute yet (first one is 09:15)."
        show = [f"{k // 60:02d}:{k % 60:02d}" for k in range(max(end - count + 1, 9 * 60 + 15), end + 1)]
    header = ["symbol", "minute_ist"]
    if day == rec.day:
        show = [m for m in show if m < at.strftime("%H:%M")]
        if not show:
            return "Order Flow: those minutes are not complete yet."
        table = build_orderflow(list(rec.rows))
        if rec.part == "2":
            if not cache.get("morning"):
                cache["morning"] = saved_table(day, 1)
            table = merge_tables(cache["morning"] or table[:1], table)
        lost = rec.gaps + ([[rec.down_since, at.isoformat(), ""]] if rec.down_since else [])
        if rec.part == "2" and show[0] < LISTEN_HANDOVER:
            lost = lost + day_gaps(day)
    else:
        morning, afternoon = saved_table(day, 1), saved_table(day, 2)
        if morning is None and afternoon is None:
            return f"Order Flow: no recording for {day}."
        table = merge_tables(morning or [header], afternoon or [header])
        lost = day_gaps(day)
    text = flow_text(day, table, show, asked=True)
    if any(g[0][11:16] <= show[-1] and g[1][11:16] >= show[0] for g in lost):
        text += "\nWARNING: the feed dropped during these minutes; numbers may be incomplete."
    return text


def poll_requests(rec, state):
    """One Telegram poll. Only fresh channel posts from the Order Flow channel are answered."""
    bot, chat = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(), os.environ.get("ORDERFLOW_CHAT_ID", "").strip()
    r = requests.get(f"https://api.telegram.org/bot{bot}/getUpdates", timeout=20,
                     params={"offset": state.get("offset", 0), "timeout": 10, "allowed_updates": '["channel_post"]'})
    body = r.json()
    if not body.get("ok"):
        raise ConnectionError(f"getUpdates HTTP {r.status_code}")
    for u in body["result"]:
        state["offset"] = u["update_id"] + 1
        post = u.get("channel_post") or {}
        if str((post.get("chat") or {}).get("id")) != chat or time.time() - post.get("date", 0) > 90:
            continue
        file_day = parse_file_request(post.get("text"), rec.day)
        if file_day:  # full-day PDF: today's is made after the close; a past day is sent by its own short job
            if file_day == rec.day:
                ok = send_order_text("Order Flow: today's full file is sent automatically after the close (about 15:50).")
            else:
                run = subprocess.run(["gh", "workflow", "run", "orderflow-day-file.yml", "-f", f"day={file_day}"], capture_output=True,
                                     text=True, env={**os.environ, "GH_TOKEN": os.environ.get("REPO_TOKEN", "")})
                ok = run.returncode == 0 and send_order_text(f"Order Flow: sending the full file for {file_day}, about a minute.")
            rec.events.append([now().isoformat(timespec="seconds"), f"on-request file {file_day} ok={ok}"])
            continue
        request = parse_request(post.get("text"), rec.day)
        if request is None:
            continue
        ok = send_order_text(request_reply(rec, request, now(), state))
        rec.events.append([now().isoformat(timespec="seconds"), f"on-request reply ok={ok}"])


def listen(rec, stop):
    """Background thread: never touches the recording; any failure is logged and retried."""
    state = {}
    while not stop.is_set() and now() < rec.end_at:
        mine = (now().strftime("%H:%M") < LISTEN_HANDOVER) == (rec.part == "1")
        if not mine:
            stop.wait(10)
            continue
        try:
            poll_requests(rec, state)
        except Exception as e:  # noqa: BLE001 - never print the URL, it carries the bot token
            log(f"request listener: {type(e).__name__}")
            stop.wait(5)


def write_enc(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "wb").write(fernet().encrypt(data))


def csv_gz(rows):
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    return gzip.compress(buf.getvalue().encode())


def alert(text):
    bot, chat = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(), os.environ.get("ORDERFLOW_CHAT_ID", "").strip()  # never scalping (owner 2026-12-17)
    if not bot or not chat or os.environ.get("DRY_RUN") == "1":
        log("ALERT (not sent): " + text)
        return os.environ.get("DRY_RUN") == "1"  # a dry run is not a failed send; missing secrets are
    try:
        r = requests.post(f"https://api.telegram.org/bot{bot}/sendMessage", timeout=20, data={"chat_id": chat, "text": text})
        if r.ok and r.json().get("ok"):  # INC-20261205-79: a refused send used to pass silently
            log("telegram alert accepted by the API")
            return True
        log(f"telegram alert FAILED: HTTP {r.status_code}")
    except Exception as e:  # noqa: BLE001 - never print the URL, it carries the bot token
        log(f"telegram alert FAILED: {type(e).__name__}")
    return False


# INC-20261205-78: the recorder stopped at 15:32 while futures traded to 15:40 and nothing noticed. Trading still seen at or
# after LATE_FROM (just before the 15:47 end) means the window may be too short again.
LATE_FROM = "15:46"


def late_trading(rows):
    """Symbols whose cumulative traded volume still rose at or after LATE_FROM."""
    before, after = {}, {}
    for r in rows:
        d = after if r[0][:5] >= LATE_FROM else before
        d[r[1]] = max(d.get(r[1], 0), int(r[3]))
    return sorted(s for s, v in after.items() if s in before and v > before[s])


SESSION = ((9, 15), (15, 44))  # futures minutes every day should have (close 15:45 from 2026-12-07, not yet observed)


def minutes_seen(rows):
    seen = {}
    for r in rows:
        seen.setdefault(r[1], set()).add(r[0][:5])
    return {s: sorted(m) for s, m in seen.items()}


def day_check_text(day, instruments, morning, afternoon):
    """Whole-day self-check message from the two part summaries.  Packet presence only; the buy/sell split is not checked."""
    (sh, sm), (eh, em) = SESSION
    expected = [f"{m // 60:02d}:{m % 60:02d}" for m in range(sh * 60 + sm, eh * 60 + em + 1)]
    judged = [i["symbol"] for n, i in enumerate(instruments) if n % 2 == 0 or not i["symbol"].startswith("SENSEX")]
    parts = [p for p in (morning, afternoon) if p and "minutes_seen" in p]
    lines, holes = [], len(parts) < 2
    for sym in judged:
        got = set()
        for p in parts:
            got.update(p["minutes_seen"].get(sym, []))
        miss = [m for m in expected if m not in got]
        holes = holes or bool(miss)
        lines.append(f"{sym}: {len(miss)} missing" + (f" ({', '.join(miss[:3])}{'...' if len(miss) > 3 else ''})" if miss else "")
                     + f", last {max(got) if got else 'none'}")
    for name, p in (("Morning", morning), ("Afternoon", afternoon)):
        if not p or "minutes_seen" not in p:
            lines.append(f"{name} part: summary NOT FOUND")
            continue
        events = [e[1] for e in p.get("connection_log", [])]
        lines.append(f"{name}: {len(p.get('gaps', []))} disconnect(s), {sum('server closed' in e for e in events)} server close(s), "
                     f"{sum('429' in e for e in events)} rate-limit reply(ies)")
    head = f"Order-flow day check {day}: " + ("HOLES FOUND" if holes else "all minutes present") + f" ({expected[0]}-{expected[-1]})"
    return "\n".join([head] + lines + ["Packets only; buy/sell split not verified."])


def morning_summary(day):
    """Part 1 commits after this job checked out the repository, so its summary is read back through the API."""
    out = subprocess.run(["gh", "api", "-H", "Accept: application/vnd.github.raw",
                          f"repos/{os.environ.get('GITHUB_REPOSITORY', 'dsoni19-byte/aios-scalp-alerts')}"
                          f"/contents/data/orderflow/{day}/part1_gaps.json.enc"],
                         capture_output=True, timeout=60, env={**os.environ, "GH_TOKEN": os.environ.get("REPO_TOKEN", "")})
    if out.returncode != 0:
        return None
    return json.loads(fernet().decrypt(out.stdout.strip()))


def main():
    part = os.environ.get("PART", "1").strip()
    force = os.environ.get("FORCE") == "1"
    today = now().strftime("%Y-%m-%d")
    if not force:
        if now().weekday() >= 5 or today in HOLIDAYS:
            log("weekend/holiday - nothing to record")
            return
    (sh, sm), (eh, em) = WINDOWS[part]
    start_at = now().replace(hour=sh, minute=sm, second=0, microsecond=0)
    end_at = now().replace(hour=eh, minute=em, second=0, microsecond=0)
    if force:
        start_at, end_at = now(), now() + dt.timedelta(minutes=int(os.environ.get("MINUTES", "3")))
    if now() > end_at:
        log("window already over - nothing to record")
        return
    instruments = resolve_futures(today)
    log("instruments: " + ", ".join(f"{i['symbol']}({i['security_id']})" for i in instruments))
    while now() < start_at:
        time.sleep(min(30, (start_at - now()).total_seconds()))
    stamp = f"part{part}" + ("_test" if force else "")
    os.makedirs("work", exist_ok=True)
    raw_path = os.path.join("work", f"{today}_{stamp}_ticks.csv.gz")
    rec = Recorder(instruments, part, end_at, raw_path)
    stop = threading.Event()
    if not force and os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("ORDERFLOW_CHAT_ID"):
        threading.Thread(target=listen, args=(rec, stop), daemon=True).start()
    if not force:  # delta entry/exit alerts (owner 2026-12-26); its own thread, never touches the recording
        import delta_alert
        threading.Thread(target=delta_alert.run, args=(rec, stop, sys.modules[__name__]), daemon=True).start()
    rec.run()
    stop.set()

    folder = os.path.join(OUT_ROOT, today)
    of = build_orderflow(rec.rows)
    write_enc(os.path.join(folder, f"{stamp}_ticks.csv.gz.enc"), open(raw_path, "rb").read())
    os.remove(raw_path)
    write_enc(os.path.join(folder, f"{stamp}_orderflow_1min.csv.gz.enc"), csv_gz(of))
    summary = {"date": today, "part": part, "window_ist": [start_at.isoformat(), end_at.isoformat()],
               "instruments": instruments, "packets_per_symbol": rec.counts, "orderflow_minutes": len(of) - 1,
               "connection_log": rec.events, "gaps": rec.gaps,
               "minutes_seen": minutes_seen(rec.rows),
               "note": "packets are feed snapshots; buy/sell split is an approximation (quote + tick rule)"}
    write_enc(os.path.join(folder, f"{stamp}_gaps.json.enc"), json.dumps(summary, indent=1).encode())
    log(f"saved {rec.n} packets, {len(of) - 1} order-flow minutes, gaps={len(rec.gaps)}; counts={rec.counts}")

    near = [i["symbol"] for i in instruments[::2]]
    empty = [s for s in near if rec.counts.get(s, 0) == 0]
    if empty and not force:
        alert(f"Order-flow recorder part {part} {today}: NO data for {', '.join(empty)}. Check the run log.")
    if rec.gaps and not force:
        alert(f"Order-flow recorder part {part} {today}: {len(rec.gaps)} feed gap(s) recorded: "
              + "; ".join(f"{g[0][11:16]}-{g[1][11:16]}" for g in rec.gaps[:5]))
    if part == "2" and not force:  # daily self-check, sent every trading day; no message by 16:00 = something is wrong
        try:
            text = day_check_text(today, instruments, morning_summary(today), summary)
            late = late_trading(rec.rows)
            if late:
                text += f"\nWARNING: trading still seen at {LATE_FROM} or later ({', '.join(late[:3])}); the recording window may be too short."
        except Exception as e:  # noqa: BLE001 - the check must never lose the recording; its failure is itself reported
            text = f"Order-flow day check {today} could not run ({type(e).__name__}). Recording files are unaffected."
        if not alert(text):  # files are already written; a red run makes GitHub notify the owner by email
            sys.exit(1)
    if empty:  # also in a test run: zero packets is never a success
        sys.exit(1)


if __name__ == "__main__":
    main()
