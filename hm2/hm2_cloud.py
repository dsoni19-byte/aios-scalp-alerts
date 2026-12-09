"""Hilega Milega on the option's own chart (PREREG.md), cloud option store. Past data only, no orders.
Public repository: log shows counts only; results are committed encrypted and a summary goes to Telegram.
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
import hm2_core as g

REPO = "dsoni19-byte/aios-scalp-alerts"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
FIRST, LAST = "2024-09-02", "2026-11-09"


def add_chunk(doc, ul, daily, count):
    """Keep, per day, the call and put of the strike that was at the money at 09:15 (fixed for the day)."""
    step = h.SPEC[ul][0]
    rows, spot0 = [], {}
    for key, d in doc["series"].items():
        if not d:
            continue
        typ = key.split("|")[0].upper()
        for r in zip(d["timestamp"], d["open"], d["high"], d["low"], d["close"], d["volume"], d["strike"], d["spot"]):
            t = dt.datetime.fromtimestamp(r[0], IST)
            m, day = t.hour * 60 + t.minute, t.date().isoformat()
            if m == h.OPEN and r[7]:
                spot0[day] = float(r[7])
            if h.OPEN <= m <= h.EOD and r[6]:
                rows.append((typ, day, m, r))
    keep = defaultdict(lambda: defaultdict(dict))
    for typ, day, m, r in rows:
        if day in spot0 and int(round(float(r[6]))) == int(round(spot0[day] / step)) * step:
            keep[day][typ][m] = r[1:6]
    for day, sides in keep.items():
        for typ, bars in sides.items():
            m = np.array(sorted(bars), np.int16)
            a = np.array([bars[i] for i in m], np.float32)
            daily[day][typ] = (m, a[:, 0], a[:, 1], a[:, 2], a[:, 3], a[:, 4])
    count[0] += len(spot0)


def line(c):
    m, o = c["main"], c["older"]
    text = (f"{m['chart']}, {m['confirm']}, {m['target']} / {m['stop']}: {m['trades']} trades, worst {m.get('worst_pts')}, "
            f"worst fall {m.get('worst_fall_pts')}, {m.get('profit_trades_pct')}% won, avg {m.get('avg_pts', 0):+} pts, total {m.get('total_pts', 0):+}")
    if o.get("trades"):
        text += f"; older years {o['trades']} trades, avg {o['avg_pts']:+}"
    return text


def message(result):
    text = ["Hilega Milega on the option's own chart (past data, no orders)."]
    for ul, r in result.items():
        text.append(f"\n{ul} {r['from']} to {r['to']} ({r['days']} days): {r['passed']} of {r['versions']} passed, {r['profit_in_both']} earned in both halves, "
                    f"typical version {r['median_version_avg_pts']} pts a trade (buying the other option instead: {r['median_other_option_avg_pts']}).")
        for c in r["cases"][:3]:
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
        daily, count = defaultdict(dict), [0]
        mine = [a for a in assets if a["name"].split("_")[0] == ul]
        with ThreadPoolExecutor(4) as pool:
            for i in range(0, len(mine), 8):
                for doc in pool.map(one, mine[i:i + 8]):
                    add_chunk(doc, ul, daily, count)
                if i % 80 == 0:
                    print(ul, "read", i, "of", len(mine), flush=True)
        days = sorted(d for d in daily if d <= LAST)
        both = sum(1 for d in days if "CE" in daily[d] and "PE" in daily[d])
        r = g.study(ul, days, daily, first=FIRST, last=LAST)
        r["days_with_call_and_put"] = f"{both} of {len(days)}"
        result[ul] = r
        print(ul, "done", r["passed"], "of", r["versions"], "passed; days with both options", r["days_with_call_and_put"], flush=True)

    folder = Path("data/hm2_test")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "result.json.gz.enc").write_bytes(box.encrypt(gzip.compress(json.dumps(result).encode())))
    reply = requests.post("https://api.telegram.org/bot%s/sendMessage" % os.environ["TELEGRAM_BOT_TOKEN"].strip(), timeout=30,
                          json={"chat_id": os.environ["SCALPING_CHAT_ID"].strip(), "text": message(result)}).json()
    print("telegram accepted" if reply.get("ok") else "telegram refused", flush=True)


if __name__ == "__main__":
    main()
