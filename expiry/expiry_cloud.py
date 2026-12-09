"""Expiry-day tickets on the cloud option store (PREREG.md). Past data only, no orders.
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

import expiry_core as c

REPO = "dsoni19-byte/aios-scalp-alerts"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
STEP = {"BANKNIFTY": 100, "NIFTY": 50, "SENSEX": 100}


def add_chunk(doc, ul, daily):
    """Per day: 09:15 index value, the 09:20 at-the-money straddle open, and for each entry minute the call and put tickets (0.5/1/1.5% out)."""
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
            if 555 <= m <= 929 and k:
                rows.append((typ, day, m, o, cl, int(round(float(k)))))
    step, want, atm = STEP[ul], {}, {}
    for day, sp in spot.items():
        if len(sp) < 300 or 555 not in sp or 559 not in sp:
            continue
        x = daily[day]
        x.setdefault("e", {})
        x["open"] = sp[555]
        atm[day] = int(round(sp[559] / step)) * step
        for e in c.ENT:
            if e - 1 in sp:
                s = sp[e - 1]
                x["e"][e] = {"s": s, "tk": {}}
                for dist in c.DIST:
                    want[(day, e, "ce", dist)] = int(round(s * (1 + dist) / step)) * step
                    want[(day, e, "pe", dist)] = int(round(s * (1 - dist) / step)) * step
    by_strike = defaultdict(list)
    for key, k in want.items():
        by_strike[(key[0], key[2], k)].append(key)
    keep = defaultdict(dict)
    straddle = defaultdict(dict)
    for typ, day, m, o, cl, k in rows:
        if m == 560 and atm.get(day) == k:
            straddle[day][typ] = o
        for key in by_strike.get((day, typ, k), ()):
            if m >= key[1]:
                keep[key][m] = (o, cl)
    for day, st in straddle.items():
        if "ce" in st and "pe" in st:
            daily[day]["s0920"] = st["ce"] + st["pe"]
    for key, bars in keep.items():
        mm = np.array(sorted(bars), np.int16)
        arr = np.array([bars[i] for i in mm], np.float32)
        daily[key[0]]["e"][key[1]]["tk"][(key[2], key[3])] = (mm, arr[:, 0], arr[:, 1])


def message(result):
    text = ["Expiry-day tickets test (past data, no orders)."]
    for ul, r in result.items():
        cal = r["calendar"]
        text.append(f"\n{ul}: expiry days found {cal['found']} (since Sep 2025: {cal['share_on_rule_weekday']}% on the rule weekday, {cal['rule_days_found_pct']}% of rule days found) "
                    f"{'VALID' if r['valid'] else 'NOT VALID'}; {r['passed']} of {r['versions']} passed, {r['profit_in_both']} earned in both periods, typical version {r['median_version_avg_pts']} pts a trade.")
        for x in r["cases"][:3]:
            k = x["check"]
            text.append(f"{'PASSED' if x['passed'] else 'best'} {x['entry']} {x['otm']} {x['structure']} sell {x['sell_at']} {x['target']}: check {k['trades']} trades, worst {k.get('worst')}, fall {k.get('worst_fall')}, "
                        f"{k.get('won_pct')}% won, avg {k.get('avg')}, without best 3 {k.get('avg_ex_best3')}; non-expiry days avg {x['non_expiry_check']}; t {x['t']}")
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

    result = {}
    for ul in STEP:
        daily = defaultdict(dict)
        mine = [x for x in assets if x["name"].split("_")[0] == ul]
        with ThreadPoolExecutor(4) as pool:
            for i in range(0, len(mine), 8):
                for doc in pool.map(one, mine[i:i + 8]):
                    add_chunk(doc, ul, daily)
                if i % 80 == 0:
                    print(ul, "read", i, "of", len(mine), flush=True)
        days = sorted(d for d in daily if "open" in daily[d] and d <= c.LAST)
        r = c.study(ul, days, daily)
        r["days_in_store"] = len(days)
        result[ul] = r
        print(ul, "done; expiry days", r["calendar"]["found"], "valid", r["valid"], "passed", r["passed"], flush=True)
        del daily
    folder = Path("data/expiry_test")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "result.json.gz.enc").write_bytes(box.encrypt(gzip.compress(json.dumps(result).encode())))
    reply = requests.post("https://api.telegram.org/bot%s/sendMessage" % os.environ["TELEGRAM_BOT_TOKEN"].strip(), timeout=30,
                          json={"chat_id": os.environ["SCALPING_CHAT_ID"].strip(), "text": message(result)}).json()
    print("telegram accepted" if reply.get("ok") else "telegram refused", flush=True)


if __name__ == "__main__":
    main()
