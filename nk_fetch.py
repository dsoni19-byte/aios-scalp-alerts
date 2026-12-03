"""Cloud fetch of past NIFTY weekly option minutes (public repository: NOTHING but counts may be printed; the data leaves only encrypted).
Reads nk_plan.json = {"cap": N, "items": [[from, to, label, side], ...]}.  Env: DHAN_CLIENT_ID, TOKEN_ENC_KEY, GH_TOKEN (read the private token file), PART, PARTS.
Writes out/raw/*.json.gz and out/calls.jsonl.  Stops by itself before the job limit; what is missing can be fetched by another run."""
import base64, gzip, json, os, subprocess, sys, time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from cryptography.fernet import Fernet

IST = timezone(timedelta(hours=5, minutes=30))
URL = "https://api.dhan.co/v2/charts/rollingoption"
FIELDS = ["open", "high", "low", "close", "oi", "volume", "strike", "spot"]
TOKEN_PATH = Path("state/token.enc")
OUT = Path("out")
STOP_AFTER_S = 330 * 60


def pull_token():
    TOKEN_PATH.parent.mkdir(exist_ok=True)
    r = subprocess.run(["gh", "api", "-H", "Accept: application/vnd.github.raw", "repos/dsoni19-byte/dhan-token-keeper/contents/state/token.enc"], capture_output=True)
    if r.returncode == 0 and r.stdout:
        TOKEN_PATH.write_bytes(r.stdout)


def token():
    tok = Fernet(os.environ["TOKEN_ENC_KEY"].strip().encode()).decrypt(TOKEN_PATH.read_bytes()).decode().strip()
    print(f"::add-mask::{tok}")
    p = tok.split(".")[1]
    cid = str(json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4))).get("dhanClientId") or "")
    return tok, cid or os.environ.get("DHAN_CLIENT_ID", "").strip()


def main():
    plan = json.loads(Path("nk_plan.json").read_text())
    part, parts = int(os.environ["PART"]), int(os.environ["PARTS"])
    blocks = sorted({x[0] for x in plan["items"]})
    mine = set(blocks[part::parts])
    items = [x for x in plan["items"] if x[0] in mine]
    cap = plan["cap"] // parts
    if os.environ.get("LIMIT", "0") not in ("", "0"):              # trial run
        items = items[:int(os.environ["LIMIT"])]
    (OUT / "raw").mkdir(parents=True, exist_ok=True)
    pull_token()
    tok, cid = token()
    used = got = bad = 0
    empty_blocks, started, last = set(), time.time(), 0.0
    print(f"part {part}: {len(items)} requests planned, cap {cap}", flush=True)
    for n, (a, b, label, side) in enumerate(items):
        if a in empty_blocks:
            continue
        while "18:10" <= datetime.now(IST).strftime("%H:%M") < "18:25":
            time.sleep(60)
        if used >= cap or time.time() - started > STOP_AFTER_S:
            print("stopping: cap or time limit", flush=True)
            break
        body = {"securityId": "13", "exchangeSegment": "NSE_FNO", "instrument": "OPTIDX", "expiryFlag": "WEEK", "expiryCode": 1, "strike": label,
                "drvOptionType": side, "requiredData": FIELDS, "fromDate": a, "toDate": b, "interval": 1}
        d, why = None, ""
        for attempt in (1, 2):                       # a network error, rate limit or expired token is tried once more
            time.sleep(max(0.0, 3.0 - (time.time() - last)))
            last = time.time()
            used += 1
            try:
                r = requests.post(URL, json=body, timeout=60, headers={"access-token": tok, "client-id": cid, "Content-Type": "application/json", "Accept": "application/json"})
                if r.status_code == 200:
                    d = (r.json().get("data") or {}).get("ce" if side == "CALL" else "pe") or {}
                    why = ""
                else:
                    why = f"HTTP {r.status_code} {str((r.json() or {}).get('errorCode', ''))[:20]}"
            except Exception as e:
                why = "EXC " + type(e).__name__
            with open(OUT / "calls.jsonl", "a") as lg:
                lg.write(json.dumps({"at": datetime.now(IST).isoformat(timespec="seconds"), "from": a, "to": b, "k": label, "side": side,
                                     "rows": len((d or {}).get("close") or []), "why": why, "cloud": True}) + "\n")
            retry = why.startswith("EXC") or "429" in why or "904" in why or "401" in why or "403" in why or "HTTP 5" in why
            if not why or not retry or used >= cap:
                break
            time.sleep(90)
            if "401" in why or "403" in why:
                pull_token()
                tok, cid = token()
        if d and d.get("close"):
            with gzip.open(OUT / "raw" / f"{a}_{label}_{side}.json.gz", "wt") as g:
                json.dump(d, g)
            got, bad = got + 1, 0
        elif not why and label == "ATM" and side == "CALL":
            empty_blocks.add(a)
            (OUT / "raw" / f"{a}.NO_DATA").write_text("success with no rows\n")
        else:
            bad += 1
            if bad >= 8:
                print(f"stopping: 8 failures in a row ({why or 'empty'})", flush=True)
                break
        if n % 200 == 0:
            print(f"part {part}: item {n}/{len(items)}, requests used {used}, files {got}", flush=True)
    print(f"part {part} end: requests used {used}, files {got}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
