"""Cheap-premium days on the cloud option store (PREREG.md). Past data only, no orders.
Public repository: log shows counts only; results committed encrypted; summary to Telegram.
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

import cheap_core as c

REPO = "dsoni19-byte/aios-scalp-alerts"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
STEP = {"BANKNIFTY": 100, "NIFTY": 50, "SENSEX": 100}
LAST = "2026-11-09"


def add_chunk(doc, ul, daily):
    """Per day and entry minute: strike at the money from the index price of minute E-1; keep that call and put (minute, open, close) from E."""
    rows, spot = [], defaultdict(dict)
    for key, d in doc["series"].items():
        if not d:
            continue
        typ = key.split("|")[0].upper()
        for ts, o, cl, k, s in zip(d["timestamp"], d["open"], d["close"], d["strike"], d["spot"]):
            t = dt.datetime.fromtimestamp(ts, IST)
            m, day = t.hour * 60 + t.minute, t.date().isoformat()
            if s and 555 <= m <= 929:
                spot[day][m] = float(s)
            if 555 <= m <= c.EOD and k:
                rows.append((typ, day, m, o, cl, int(round(float(k)))))
    atm = {}
    for day, sp in spot.items():
        for e in c.ENTRIES:
            if e - 1 in sp and 555 in sp:
                late = [v for m, v in sp.items() if m <= 869]
                if not late:
                    continue
                atm[(day, e)] = int(round(sp[e - 1] / STEP[ul])) * STEP[ul]
                x = daily[day]
                x.setdefault("move", {})[e] = abs(sp[max(m for m in sp if m <= 869)] - sp[e - 1])
                x.setdefault("s", {})[e] = sp[e - 1]
                x["d"] = sp[555]
    keep = defaultdict(dict)
    for typ, day, m, o, cl, k in rows:
        for e in c.ENTRIES:
            if atm.get((day, e)) == k and m >= e:
                keep[(day, e, typ)][m] = (o, cl)
    for (day, e, typ), bars in keep.items():
        mm = np.array(sorted(bars), np.int16)
        a = np.array([bars[i] for i in mm], np.float32)
        daily[day].setdefault(typ.lower(), {})[e] = (mm, a[:, 0], a[:, 1])


def line(x):
    k = x["check"]
    n = x["not_cheap_check"]
    return (f"{x['structure']} {x['entry']} cheapest {x['cheapest']}, {x['exit']}: check period {k['trades']} trades, worst {k.get('worst')}, "
            f"worst fall {k.get('worst_fall')}, {k.get('won_pct')}% won, avg {k.get('avg', 0):+}; not-cheap days avg {n.get('avg')}; t {x['t']}")


def message(result):
    text = ["Cheap-premium days test (past data, no orders)."]
    for ul, r in result.items():
        text.append(f"\n{ul}: {r['passed']} of {r['versions']} passed, {r['profit_in_both']} earned in both periods, typical version {r['median_version_avg_pts']} pts a trade; "
                    f"random days passed at most {max(r['coin_toss_passed'])}. Cheap days {r['cheap_days']}.")
        for x in r["cases"][:3]:
            text.append(("PASSED " if x["passed"] else "best ") + line(x))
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
            assets += [a for a in got if a["name"].split("_")[0] in STEP and a["name"].endswith(".enc")]
            if len(got) < 100:
                break
            page += 1
    print("store files:", len(assets), flush=True)

    def one(a):
        raw = get(a["url"], headers=dict(hdr, Accept="application/octet-stream")).content
        return json.loads(gzip.decompress(box.decrypt(raw)))

    result = {}
    for ul in STEP:
        daily = defaultdict(dict)
        mine = [a for a in assets if a["name"].split("_")[0] == ul]
        with ThreadPoolExecutor(4) as pool:
            for i in range(0, len(mine), 8):
                for doc in pool.map(one, mine[i:i + 8]):
                    add_chunk(doc, ul, daily)
                if i % 80 == 0:
                    print(ul, "read", i, "of", len(mine), flush=True)
        days = sorted(d for d in daily if d <= LAST)
        r = c.study(ul, days, daily)
        r["days_in_store"] = len(days)
        result[ul] = r
        print(ul, "done", r["passed"], "of", r["versions"], "passed", flush=True)

    folder = Path("data/cheap_test")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "result.json.gz.enc").write_bytes(box.encrypt(gzip.compress(json.dumps(result).encode())))
    reply = requests.post("https://api.telegram.org/bot%s/sendMessage" % os.environ["TELEGRAM_BOT_TOKEN"].strip(), timeout=30,
                          json={"chat_id": os.environ["SCALPING_CHAT_ID"].strip(), "text": message(result)}).json()
    print("telegram accepted" if reply.get("ok") else "telegram refused", flush=True)


if __name__ == "__main__":
    main()
