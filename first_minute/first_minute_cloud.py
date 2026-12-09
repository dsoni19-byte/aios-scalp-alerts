"""Gap + first-minute direction (research/scripts/gap_open_2026-12-04/PREREG_first_minute.md, rules unchanged), run on the cloud option store.
Past data only, no orders.  Public repository: the log shows counts only; results go to Telegram and are committed encrypted.
Env: TOKEN_ENC_KEY, GH_TOKEN (this repo), TELEGRAM_BOT_TOKEN, SCALPING_CHAT_ID."""
import datetime as dt
import gzip
import json
import os
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import requests
from cryptography.fernet import Fernet

REPO = "dsoni19-byte/aios-scalp-alerts"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
BOX = Fernet(os.environ["TOKEN_ENC_KEY"].strip().encode())
HDR = {"Authorization": "Bearer " + os.environ["GH_TOKEN"]}
DAILY = json.loads(gzip.decompress(BOX.decrypt(open(os.path.join(os.path.dirname(__file__), "daily.enc"), "rb").read())))
SETUP = {"NIFTY": (50, 2 + 40 / 65, "2024-09-01"), "BANKNIFTY": (100, 4 + 40 / 30, "2024-01-01")}


def get(url, **kw):
    last = "no reply"
    for a in range(8):
        pause = 0
        try:
            r = requests.get(url, timeout=90, **kw)
            if r.status_code == 200:
                return r
            last = "HTTP %d" % r.status_code
            if r.status_code in (403, 429, 502, 503):
                h = r.headers
                if str(h.get("retry-after", "")).isdigit():
                    pause = int(h["retry-after"])
                elif h.get("x-ratelimit-remaining") == "0" and str(h.get("x-ratelimit-reset", "")).isdigit():
                    pause = int(h["x-ratelimit-reset"]) - int(time.time())
                pause = max(0, min(pause, 600))
        except requests.RequestException as e:
            last = type(e).__name__
        wait = max(5 * (a + 1), pause)
        print("download retry", a + 1, "of 8:", last, "- waiting", wait, "s", flush=True)
        time.sleep(wait)
    raise SystemExit("download failed: " + last)


def assets():
    out = []
    for year in range(2021, 2027):
        rel = get(f"https://api.github.com/repos/{REPO}/releases/tags/option-store-{year}", headers=HDR).json()
        page = 1
        while True:
            got = get(f"https://api.github.com/repos/{REPO}/releases/{rel['id']}/assets?per_page=100&page={page}", headers=HDR).json()
            out += [a for a in got if a["name"].split("_")[0] in SETUP and a["name"].endswith(".enc")]
            if len(got) < 100:
                break
            page += 1
    return out


def chunk(asset):
    """-> {day: (spot {minute: close}, book {(ce|pe, strike): {minute: open}})} for minutes up to 09:30."""
    raw = get(asset["url"], headers=dict(HDR, Accept="application/octet-stream")).content
    doc = json.loads(gzip.decompress(BOX.decrypt(raw)))
    days = defaultdict(lambda: ({}, {}))
    for key, d in doc["series"].items():
        if not d:
            continue
        side = key.split("|")[0]
        for ts, o, k, s in zip(d["timestamp"], d["open"], d["strike"], d["spot"]):
            t = dt.datetime.fromtimestamp(ts, IST)
            m = t.hour * 60 + t.minute
            if 555 <= m <= 570:
                spot, book = days[t.date().isoformat()]
                spot[m] = float(s)
                book.setdefault((side, int(round(float(k)))), {})[m] = float(o)
    return doc["underlying"], dict(days)


def stats(v):
    return (len(v), float(np.mean(v)) if v else 0.0, float(np.mean(v) / (np.std(v, ddof=1) / np.sqrt(len(v)))) if len(v) > 2 else 0.0)


def run(ul, data):
    step, fixed, split = SETUP[ul]
    cost = lambda x: fixed + 0.0015 * x
    j = DAILY[ul]
    dates = [dt.datetime.fromtimestamp(t, IST).date().isoformat() for t in j["timestamp"]]
    gaps = {dates[i]: ((j["open"][i] - j["close"][i - 1]) / j["close"][i - 1], j["open"][i]) for i in range(1, len(dates))}
    cover = defaultdict(int)
    res = defaultdict(list)
    for day in sorted(d for d in gaps if min(data) <= d <= max(data)):
        cover["trading days"] += 1
        spot, book = data.get(day, ({}, {}))
        gap, op = gaps[day]
        if 555 not in spot:
            cover["no 09:15 data"] += 1
            continue
        if spot[555] == op:
            cover["first minute flat"] += 1
            continue
        d = 1 if spot[555] > op else -1
        size = ">=0.35" if abs(gap) >= .0035 else "0.20-0.35" if abs(gap) >= .002 else "<0.20"
        keys = [("ALL", "", ""), ("up" if gap > 0 else "down", "with" if d * gap > 0 else "against", size)]
        for money, off in (("ATM", 0), ("OTM", 4)):
            ob = book.get(("ce" if d > 0 else "pe", int(round(op / step)) * step + d * off * step), {})
            if not ob.get(556):
                cover[f"{money} no 09:16 price"] += 1
                continue
            cover[f"{money} priced"] += 1
            for ex in (557, 558, 559, 560, 570):
                if not ob.get(ex):
                    cover[f"{money} no exit price"] += 1
                    continue
                gross = ob[ex] - ob[556]
                for key in keys:
                    res[key + (money, ex)].append((day, gross - cost(ob[ex]), gross))
    rows, passed = {}, []
    for k, z in res.items():
        a = stats([v for d_, v, _ in z if d_ < split])
        b = stats([v for d_, v, _ in z if d_ >= split])
        rows["|".join(map(str, k))] = {"early": a, "later": b, "before_cost": float(np.mean([g for *_, g in z]))}
        if a[0] >= 30 and a[1] > 0 and a[2] >= 2 and b[0] >= 30 and b[1] > 0 and b[2] >= 2:
            passed.append("|".join(map(str, k)))
    return {"from": min(data), "to": max(data), "coverage": dict(cover), "versions": len(rows), "passed": passed, "rows": rows}


def main():
    todo = assets()
    print("store files:", len(todo), flush=True)
    data = {ul: {} for ul in SETUP}
    with ThreadPoolExecutor(6) as pool:
        for n, (ul, days) in enumerate(pool.map(chunk, todo)):
            data[ul].update(days)
            if n % 200 == 0:
                print("read", n, flush=True)
    result = {ul: run(ul, data[ul]) for ul in SETUP}
    out = os.path.join("data", "first_minute")
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "result.json.gz.enc"), "wb") as f:
        f.write(BOX.encrypt(gzip.compress(json.dumps(result).encode())))
    text = ["Gap + first-minute test (past data, no orders), same rules, full option store:"]
    for ul, r in result.items():
        c = r["coverage"]
        text.append(f"{ul} {r['from']} to {r['to']}: {c.get('ATM priced', 0)} of {c.get('trading days', 0)} days priced; "
                    f"{len(r['passed'])} of {r['versions']} versions passed.")
        for ex in (557, 560, 570):
            row = r["rows"].get(f"ALL|||ATM|{ex}")
            if row:
                text.append(f"  buy 09:16, sell 09:{ex - 540}: after cost {row['early'][1]:+.1f} (older) / {row['later'][1]:+.1f} (newer); before cost {row['before_cost']:+.1f}")
    reply = requests.post("https://api.telegram.org/bot%s/sendMessage" % os.environ["TELEGRAM_BOT_TOKEN"].strip(), timeout=30,
                          json={"chat_id": os.environ["SCALPING_CHAT_ID"].strip(), "text": "\n".join(text)[:4000]}).json()
    print("telegram accepted" if reply.get("ok") else "telegram refused", flush=True)


main()
