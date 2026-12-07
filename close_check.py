"""One-off cloud check for 7 Dec 2026 (first day of the 15:45 derivatives close). Read-only. Sends plain results to Telegram.
Waits in the cloud until 15:52 (Dhan minutes) and from 16:45 until 17:15 at the latest (the after-close copy is started at 16:35). The repository is public: print counts only,
never tokens, replies or price data.  Env: TOKEN_ENC_KEY, GH_TOKEN (reads the private keeper repo), TELEGRAM_BOT_TOKEN, SCALPING_CHAT_ID; DRY_RUN=1."""
import base64
import datetime as dt
import gzip
import json
import os
import subprocess
import time
from zoneinfo import ZoneInfo

import requests
from cryptography.fernet import Fernet

IST = ZoneInfo("Asia/Kolkata")
DAY = "2026-12-07"
DH = "https://api.dhan.co/v2"
KEEPER = "repos/dsoni19-byte/dhan-token-keeper/contents"
LAST_MINUTES = ["15:40", "15:41", "15:42", "15:43", "15:44"]   # candle stamps are start times: 15:44 ends at 15:45
DRY = os.environ.get("DRY_RUN", "") == "1"


def gh(path, raw=True):
    args = ["gh", "api"] + (["-H", "Accept: application/vnd.github.raw"] if raw else []) + [path]
    return subprocess.run(args, capture_output=True, check=True, timeout=120).stdout


def tell(text):
    print(text, flush=True)
    if DRY:
        return
    for attempt in range(4):
        try:
            j = requests.post("https://api.telegram.org/bot%s/sendMessage" % os.environ["TELEGRAM_BOT_TOKEN"].strip(), timeout=20,
                              json={"chat_id": os.environ["SCALPING_CHAT_ID"].strip(), "text": text[:4000]}).json()
            print("telegram accepted" if j.get("ok") else "telegram refused", flush=True)
            if j.get("ok"):
                return
        except requests.RequestException as e:
            print("telegram error", type(e).__name__, flush=True)
        time.sleep(10)
    raise SystemExit("telegram not sent")


def wait_until(h, m):
    target = dt.datetime(2026, 12, 7, h, m, tzinfo=IST)
    while not DRY and dt.datetime.now(IST) < target:
        time.sleep(30)


def post(path, body):
    # the key is read again each time: it is renewed during the day
    tok = Fernet(os.environ["TOKEN_ENC_KEY"].strip().encode()).decrypt(gh(KEEPER + "/state/token.enc")).decode().strip()
    p = tok.split(".")[1]
    cid = str(json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4))).get("dhanClientId") or "")
    r = requests.post(DH + path, json=body, timeout=40, headers={"access-token": tok, "client-id": cid, "Content-Type": "application/json"})
    r.raise_for_status()
    time.sleep(4)
    return r.json()


def dhan_check():
    out = {}
    for name, sid, seg in (("NIFTY", 13, "NSE_FNO"), ("BANKNIFTY", 25, "NSE_FNO"), ("SENSEX", 51, "BSE_FNO")):
        for attempt in range(3):
            try:
                under = {"UnderlyingScrip": sid, "UnderlyingSeg": "IDX_I"}
                exp = sorted(e for e in post("/optionchain/expirylist", under)["data"] if e > DAY)[0]
                chain = post("/optionchain", dict(under, Expiry=exp))["data"]
                strike = min(chain["oc"], key=lambda k: abs(float(k) - chain["last_price"]))
                j = post("/charts/intraday", {"securityId": str(chain["oc"][strike]["ce"]["security_id"]), "exchangeSegment": seg, "instrument": "OPTIDX",
                                              "interval": "1", "fromDate": DAY + " 13:00:00", "toDate": DAY + " 16:00:00"})
                stamps = {dt.datetime.fromtimestamp(t, IST).strftime("%H:%M") for t in j["timestamp"]}
                out[name] = {"have": [m for m in LAST_MINUTES if m in stamps], "last": max(stamps)}
                break
            except Exception as e:
                out[name] = {"error": type(e).__name__}
                time.sleep(20)
    return out


def cloud_check():
    folder = f"{KEEPER}/collect/h7/{DAY}"
    names = [x["name"] for x in json.loads(gh(folder, raw=False))]
    out = {}
    for name, prefix in (("NIFTY", f"dhan_normalized_NIFTY_{DAY}__"), ("BANKNIFTY", f"dhan_normalized_{DAY}__"), ("SENSEX", f"dhan_normalized_SENSEX_{DAY}__")):
        files = sorted(n for n in names if n.startswith(prefix))
        if not files:
            out[name] = {"error": "no file"}
            continue
        seen = {line[11:16] for line in gzip.decompress(gh(f"{folder}/{files[-1]}")).decode().splitlines()[1:]}
        out[name] = {"have": [m for m in LAST_MINUTES if m in seen], "last": max(seen)}
    return out


def saved_check():
    while True:
        result = cloud_check()
        if DRY or all(len(r.get("have", [])) == 5 for r in result.values()) or dt.datetime.now(IST) >= dt.datetime(2026, 12, 7, 17, 15, tzinfo=IST):
            return result
        time.sleep(180)


def step(label, check, head_ok, head_bad):
    try:
        result = check()
    except Exception as e:
        tell(f"7 Dec {label}: the check itself failed ({type(e).__name__}). Please ask Claude to run it again.")
        return
    ok = all(len(r.get("have", [])) == 5 for r in result.values())
    rows = [f"{n}: could not check ({r['error']})" if "error" in r else f"{n}: last minute {r['last']}, {len(r['have'])} of 5 minutes from 15:40 to 15:44"
            for n, r in result.items()]
    tell("\n".join([head_ok if ok else head_bad] + rows))


if not DRY:
    tell("7 Dec closing check is running in the cloud (your PC is not needed). First result about 3:55 pm; second between 4:45 and 5:15 pm (this replaces the 4:25 time said earlier).")
wait_until(15, 52)
step("closing check", dhan_check,
     "7 Dec closing check: YES, trading data runs to 3:45 pm (one option checked per index).",
     "7 Dec closing check: NOT all the minutes up to 3:45 pm are there.")
wait_until(16, 45)
step("cloud copy", saved_check,
     "7 Dec cloud copy: the minutes up to 3:45 pm are saved for all three indexes.",
     "7 Dec cloud copy: by 5:15 pm not all the minutes up to 3:45 pm were saved.")
