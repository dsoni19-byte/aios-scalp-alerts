"""Hilega Milega option test on the cloud option store (rules: PREREG.md). Past data only, no orders.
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

import hm_core as h

REPO = "dsoni19-byte/aios-scalp-alerts"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
FIRST, LAST = "2024-09-02", "2026-11-09"


def add_chunk(doc, spot, books):
    """Index price per minute (kept one minute late: the store's minute value is not assumed to be known at its own open)
    and option bars up to the 14:30 close."""
    for key, d in doc["series"].items():
        if not d:
            continue
        typ = key.split("|")[0].upper()
        for ts, o, hi, lo, c, k, s in zip(d["timestamp"], d["open"], d["high"], d["low"], d["close"], d["strike"], d["spot"]):
            t = dt.datetime.fromtimestamp(ts, IST)
            m, day = t.hour * 60 + t.minute, t.date().isoformat()
            if s and h.OPEN <= m < h.LAST_MIN:
                spot[day][m + 1] = float(s)
            if h.OPEN <= m <= h.EOD and k:
                books[day].setdefault((typ, int(round(float(k)))), {})[m] = (o, hi, lo, c)


def pack(books):
    out = {}
    for day, bars in books.items():
        out[day] = {}
        for key, rows in bars.items():
            m = np.array(sorted(rows), np.int16)
            a = np.array([rows[i] for i in m], np.float32)
            out[day][key] = (m, a[:, 0], a[:, 1], a[:, 2], a[:, 3])
    return out


def line(c):
    m, o = c["main"], c["older"]
    text = (f"{m['chart']} chart, {m['confirm']}, +{m['target'].lstrip('+')} / {m['stop']}: {m['trades']} trades, worst {m.get('worst_pts')}, "
            f"worst fall {m.get('worst_fall_pts')}, {m.get('profit_trades_pct')}% won, avg {m.get('avg_pts'):+} pts, total {m.get('total_pts'):+}")
    if o.get("trades"):
        text += f"; older years {o['trades']} trades, avg {o['avg_pts']:+}, total {o['total_pts']:+}"
    return text


def message(result):
    text = ["Hilega Milega option test (past data, no orders)."]
    for ul, r in result.items():
        text.append(f"\n{ul} {r['from']} to {r['to']} ({r['days']} days, older {r['older_days']}): {r['passed']} of {r['versions']} passed, "
                    f"{r['profit_in_both']} earned in both halves, typical version {r['median_version_avg_pts']:+} pts a trade; "
                    f"coin-toss passed at most {max(r['coin_toss_passed'])}. Priced signals {r['priced']}.")
        for c in r["cases"][:4]:
            text.append(("PASSED " if c["passed"] else "best ") + line(c))
    return "\n".join(text)[:4000]


def main():
    import requests
    from cryptography.fernet import Fernet
    box = Fernet(os.environ["TOKEN_ENC_KEY"].strip().encode())
    hdr = {"Authorization": "Bearer " + os.environ["GH_TOKEN"]}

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
            assets += [a for a in got if a["name"].split("_")[0] in h.SPEC and a["name"].endswith(".enc")]
            if len(got) < 100:
                break
            page += 1
    print("store files:", len(assets), flush=True)

    def one(a):
        raw = get(a["url"], headers=dict(hdr, Accept="application/octet-stream")).content
        return json.loads(gzip.decompress(box.decrypt(raw)))

    result = {}
    for ul in h.SPEC:
        spot, books = defaultdict(dict), defaultdict(dict)
        mine = [a for a in assets if a["name"].split("_")[0] == ul]
        with ThreadPoolExecutor(4) as pool:
            for i in range(0, len(mine), 8):
                for doc in pool.map(one, mine[i:i + 8]):
                    add_chunk(doc, spot, books)
                if i % 80 == 0:
                    print(ul, "read", i, "of", len(mine), flush=True)
        days = sorted(d for d in spot if len(spot[d]) >= 300 and d <= LAST)
        packed = pack(books)
        del books
        r = h.study(ul, days, spot, packed, first=FIRST, last=LAST)
        sig = h.signals(days, spot)
        step = h.SPEC[ul][0]
        main_idx = [n for n, d in enumerate(days) if FIRST <= d <= LAST]
        total = priced = 0
        for n in main_idx:
            if (1, 0) in sig and n in sig[(1, 0)]:
                total += 1
                m, _, px = sig[(1, 0)][n]
                priced += ("CE", int(round(px / step)) * step) in packed.get(days[n], {})
        r["priced"] = f"{priced} of {total}"
        result[ul] = r
        print(ul, "done", r["passed"], "of", r["versions"], "passed", flush=True)

    folder = Path("data/hm_test")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "result.json.gz.enc").write_bytes(box.encrypt(gzip.compress(json.dumps(result).encode())))
    reply = requests.post("https://api.telegram.org/bot%s/sendMessage" % os.environ["TELEGRAM_BOT_TOKEN"].strip(), timeout=30,
                          json={"chat_id": os.environ["SCALPING_CHAT_ID"].strip(), "text": message(result)}).json()
    print("telegram accepted" if reply.get("ok") else "telegram refused", flush=True)


if __name__ == "__main__":
    main()
