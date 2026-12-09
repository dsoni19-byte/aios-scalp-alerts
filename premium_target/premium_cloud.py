"""Premium-target exits on the cloud option store (PREREG_CLOUD.md). Past data only, no orders.
Public repository: the log shows counts only; full results are committed encrypted and a summary goes to Telegram.
Env: TOKEN_ENC_KEY, GH_TOKEN (this repo), TELEGRAM_BOT_TOKEN, SCALPING_CHAT_ID."""
import datetime as dt
import gzip
import json
import os
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

import premium_target as p

REPO = "dsoni19-byte/aios-scalp-alerts"
OLD_FIRST, MAIN_FIRST, MAIN_LAST = "2021-12-01", "2024-09-02", "2026-11-09"
SETUP = {"BANKNIFTY": (100, 200, 4 + 40 / 30), "NIFTY": (50, 100, 2 + 40 / 65)}
LEAD = (0, "fade", "gap_down", 0, p.EXITS.index((("pct", 100), 30)))


def daily_table(j):
    days = [dt.datetime.fromtimestamp(t, p.IST).date().isoformat() for t in j["timestamp"]]
    return {days[i]: (j["open"][i], (j["open"][i] - j["close"][i - 1]) / j["close"][i - 1]) for i in range(1, len(days))}


def wanted_strikes(op, step, out):
    atm = int(round(op / step)) * step
    return {("CE", atm), ("CE", atm + out), ("PE", atm), ("PE", atm - out)}


def add_chunk(doc, d1, step, out, books, spots):
    """Keep only the minutes and strikes the test needs from one store file."""
    wanted = {}
    for key, d in doc["series"].items():
        if not d:
            continue
        typ = key.split("|")[0].upper()
        for ts, o, h, l, c, k, s in zip(d["timestamp"], d["open"], d["high"], d["low"], d["close"], d["strike"], d["spot"]):
            t = dt.datetime.fromtimestamp(ts, p.IST)
            m, day = t.hour * 60 + t.minute, t.date().isoformat()
            if day not in d1 or not 555 <= m <= p.EOD:
                continue
            if s:
                spots[day][m] = float(s)
            if day not in wanted:
                wanted[day] = wanted_strikes(d1[day][0], step, out)
            strike = (typ, int(round(float(k))))
            if strike in wanted[day]:
                books[day].setdefault(strike, {})[m] = (o, h, l, c)


def use(ul, d1, books, spots):
    step, out, fixed = SETUP[ul]

    def load_book(day, files, wanted):
        result = {}
        for key in wanted:
            bars = books[day].get(key)
            if bars:
                m = np.array(sorted(bars))
                a = np.array([bars[i] for i in m], float)
                result[key] = (m, a[:, 0], a[:, 1], a[:, 2], a[:, 3])
        return result

    p.STEP, p.STRIKES, p.FIRST = step, [0, out], OLD_FIRST
    p.option_index = lambda: {d: None for d in books if books[d] and d <= MAIN_LAST}
    p.daily = lambda: d1
    p.load_book = load_book
    p.index_open_at = lambda day: {m + 1: v for m, v in spots[day].items()}
    p.cost = lambda px: fixed + 0.0015 * px


def window(arrays, first, last):
    days = arrays[0]
    keep = np.array([first <= d <= last for d in days], bool)
    return ([d for d in days if first <= d <= last],) + tuple(a[keep] for a in arrays[1:])


def key_of(row):
    return row["e"], row["rule"], row["group"], row["si"], row["x"]


def study(arrays):
    main = window(arrays, MAIN_FIRST, MAIN_LAST)
    old = window(arrays, OLD_FIRST, "2024-08-31")
    out = p.analyse(*main)
    rows = p.search(main[0], main[1], main[2], main[3])
    passed = [r for r in rows if r["passed"]]
    strongest = sorted((r for r in rows if r["both"]), key=lambda r: -min(r["early"][2], r["later"][2]))[:5]
    chosen = list(dict.fromkeys([key_of(r) for r in passed + strongest] + [LEAD]))
    now = {key_of(r): r for r in rows}
    out["older_days"] = len(old[0])
    out["older_check"] = []
    if old[0]:
        before = {key_of(r): r for r in p.search(old[0], old[1], old[2], old[3])}
        for k in chosen:
            out["older_check"].append({"main": p.describe(now[k], *main), "older": p.describe(before[k], *old), "is_lead": k == LEAD})
    return out


def line(c):
    return (f"{c['entry']} {c['rule']} {c['days']} {c['strike']} {c['target']} stop {c['stop']}: {c['trades']} trades, "
            f"{c['profit_trades_pct']}% profitable, avg {c['avg_pts']:+} pts ({c['avg_pct']:+}%), total {c['total_pts']:+}, worst {c['worst_pts']}")


def message(result):
    text = ["Premium-target test, close 2:30 (past data, no orders)."]
    for ul, r in result.items():
        text.append(f"\n{ul} {r['from']} to {r['to']}: {r['passed']} of {r['versions']} passed "
                    f"(random picking passed at most {max(r['coin_toss_passed'])}).")
        for item in r["older_check"][:2] + [x for x in r["older_check"][2:] if x["is_lead"]]:
            o = item["older"]
            text.append(("Earlier BANKNIFTY idea: " if item["is_lead"] else "Strong case: ") + line(item["main"]))
            text.append(f"  same on 2021-24: {o['trades']} trades, avg {o['avg_pts']:+} pts, total {o['total_pts']:+}")
    return "\n".join(text)[:4000]


def main():
    import requests
    from cryptography.fernet import Fernet
    box = Fernet(os.environ["TOKEN_ENC_KEY"].strip().encode())
    hdr = {"Authorization": "Bearer " + os.environ["GH_TOKEN"]}
    here = Path(__file__).resolve().parent
    daily = json.loads(gzip.decompress(box.decrypt((here.parent / "first_minute" / "daily.enc").read_bytes())))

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

    assets = []
    for year in range(2021, 2027):
        rel = get(f"https://api.github.com/repos/{REPO}/releases/tags/option-store-{year}", headers=hdr).json()
        page = 1
        while True:
            got = get(f"https://api.github.com/repos/{REPO}/releases/{rel['id']}/assets?per_page=100&page={page}", headers=hdr).json()
            assets += [a for a in got if a["name"].split("_")[0] in SETUP and a["name"].endswith(".enc")]
            if len(got) < 100:
                break
            page += 1
    print("store files:", len(assets), flush=True)

    result = {}
    for ul, (step, out, _) in SETUP.items():
        d1 = daily_table(daily[ul])
        books, spots = defaultdict(dict), defaultdict(dict)

        def one(a):
            raw = get(a["url"], headers=dict(hdr, Accept="application/octet-stream")).content
            return json.loads(gzip.decompress(box.decrypt(raw)))

        mine = [a for a in assets if a["name"].split("_")[0] == ul]
        with ThreadPoolExecutor(4) as pool:
            for i in range(0, len(mine), 8):
                for doc in pool.map(one, mine[i:i + 8]):
                    add_chunk(doc, d1, step, out, books, spots)
                if i % 80 == 0:
                    print(ul, "read", i, "of", len(mine), flush=True)
        use(ul, d1, books, spots)
        result[ul] = study(p.build())

    folder = Path("data/premium_target")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "result.json.gz.enc").write_bytes(box.encrypt(gzip.compress(json.dumps(result).encode())))
    reply = requests.post("https://api.telegram.org/bot%s/sendMessage" % os.environ["TELEGRAM_BOT_TOKEN"].strip(), timeout=30,
                          json={"chat_id": os.environ["SCALPING_CHAT_ID"].strip(), "text": message(result)}).json()
    print("telegram accepted" if reply.get("ok") else "telegram refused", flush=True)


if __name__ == "__main__":
    main()
