"""Winner anatomy on the cloud option store (PREREG.md). Past data only, no orders.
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

import anatomy_core as a
import cheap_core as c

REPO = "dsoni19-byte/aios-scalp-alerts"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
STEP = {"BANKNIFTY": 100, "NIFTY": 50, "SENSEX": 100}


def add_chunk(doc, ul, daily):
    rows, spot = [], defaultdict(dict)
    for key, d in doc["series"].items():
        if not d:
            continue
        typ = key.split("|")[0].lower()
        for ts, o, cl, k, s in zip(d["timestamp"], d["open"], d["close"], d["strike"], d["spot"]):
            t = dt.datetime.fromtimestamp(ts, IST)
            m, day = t.hour * 60 + t.minute, t.date().isoformat()
            if s and 555 <= m <= 929:
                spot[day][m] = float(s)
            if 555 <= m <= c.EOD and k:
                rows.append((typ, day, m, o, cl, int(round(float(k)))))
    atm = {}
    for day, sp in spot.items():
        if len(sp) < 300 or 555 not in sp:
            continue
        last = sp[max(sp)]
        x = daily[day]
        x.update(open=sp[555], hi=max(sp.values()), lo=min(sp.values()), close=last)
        x.setdefault("e", {})
        for e in a.ENT:
            if e - 1 in sp:
                before = [v for m, v in sp.items() if m <= e - 1]
                x["e"][e] = {"s": sp[e - 1], "hi": max(before), "lo": min(before)}
                atm[(day, e)] = int(round(sp[e - 1] / STEP[ul])) * STEP[ul]
    keep = defaultdict(dict)
    for typ, day, m, o, cl, k in rows:
        for e in a.ENT:
            if atm.get((day, e)) == k and m >= e:
                keep[(day, e, typ)][m] = (o, cl)
    for (day, e, typ), bars in keep.items():
        mm = np.array(sorted(bars), np.int16)
        arr = np.array([bars[i] for i in mm], np.float32)
        daily[day]["e"][e][typ] = (mm, arr[:, 0], arr[:, 1])


def message(r):
    text = ["Winner anatomy test (past data, no orders).",
            f"Rules searched: {r['candidates']} candidates; best in-sample t {r['best_choose_t_real']} (shuffled data best: median {sorted(r['best_choose_t_shuffled'])[len(r['best_choose_t_shuffled']) // 2]}).",
            f"Passed on the newest years: {r['passed']} of 3."]
    for x in r["top3"]:
        text.append(f"\n{x['entry']} {x['side']} {x['exit']} if {x['rule']}: chosen {x['choose']['trades']} trades avg {x['choose']['avg']:+} t {x['choose']['t']}; "
                    f"CHECK {x['check']['trades']} trades avg {x['check']['avg']:+} t {x['check']['t']}")
        for u, v in x["per_index"].items():
            text.append(f"  {u}: {v['trades']} trades, avg {v['avg']:+}, worst {v['worst']}, fall {v['worst_fall']}, run {v['losing_run']}, no-rule avg {v['no_rule_avg']}")
    for e, rows in r["anatomy"].items():
        text.append(f"{e}: winners {rows['choose']['winner_share']}% / {rows['check']['winner_share']}% of buys")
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
            assets += [x for x in got if x["name"].split("_")[0] in STEP and x["name"].endswith(".enc")]
            if len(got) < 100:
                break
            page += 1
    print("store files:", len(assets), flush=True)

    def one(x):
        raw = get(x["url"], headers=dict(hdr, Accept="application/octet-stream")).content
        return json.loads(gzip.decompress(box.decrypt(raw)))

    parts, days_by = {}, {}
    for ul in STEP:
        daily = defaultdict(dict)
        mine = [x for x in assets if x["name"].split("_")[0] == ul]
        with ThreadPoolExecutor(4) as pool:
            for i in range(0, len(mine), 8):
                for doc in pool.map(one, mine[i:i + 8]):
                    add_chunk(doc, ul, daily)
                if i % 80 == 0:
                    print(ul, "read", i, "of", len(mine), flush=True)
        days = sorted(d for d in daily if "close" in daily[d])
        weekdays = [dt.date.fromisoformat(d).weekday() for d in days]
        parts[ul] = a.samples(ul, days, daily, weekdays)
        days_by[ul] = days
        print(ul, "samples", {f"{e}": len(parts[ul][e]["f"]) for e in a.ENT}, flush=True)
        del daily
    result = a.run(parts, days_by)
    result["days"] = {u: len(d) for u, d in days_by.items()}
    folder = Path("data/anatomy_test")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "result.json.gz.enc").write_bytes(box.encrypt(gzip.compress(json.dumps(result).encode())))
    reply = requests.post("https://api.telegram.org/bot%s/sendMessage" % os.environ["TELEGRAM_BOT_TOKEN"].strip(), timeout=30,
                          json={"chat_id": os.environ["SCALPING_CHAT_ID"].strip(), "text": message(result)}).json()
    print("telegram accepted" if reply.get("ok") else "telegram refused", "passed", result["passed"], flush=True)


if __name__ == "__main__":
    main()
