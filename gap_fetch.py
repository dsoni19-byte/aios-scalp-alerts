"""Cloud download of the opening minutes (09:15-09:21) of past NIFTY weekly options, one day at a time (owner request 2026-12-04).
Public repository: NOTHING but counts may be printed; the data leaves only encrypted.  Same token route as nk_fetch.py.
Reads gap_plan.json = {"items": [[day, "CALL"|"PUT", atm_strike, +1|-1], ...]}.  Writes out/replies.jsonl.  Stops by itself before the job limit."""
import json, os, time
from datetime import datetime
from pathlib import Path

import requests

from nk_fetch import IST, URL, pull_token, token

FIELDS = ["open", "high", "low", "close", "volume", "strike", "spot"]
OUT = Path("out")
STEP, OTM, STOP_AFTER_S = 50, 100, 330 * 60


def main():
    items = json.loads(Path("gap_plan.json").read_text())["items"]
    if os.environ.get("LIMIT", "0") not in ("", "0"):              # trial run
        items = items[:int(os.environ["LIMIT"])]
    OUT.mkdir(exist_ok=True)
    pull_token()
    auth = list(token())
    state = {"last": 0.0, "got": 0, "bad": 0, "streak": 0}
    started = time.time()

    def get(day, side, off):
        """One reply, kept rows 09:15-09:21 of that day; None if there are none."""
        label = "ATM" if off == 0 else f"ATM{off:+d}"
        body = {"securityId": "13", "exchangeSegment": "NSE_FNO", "instrument": "OPTIDX", "expiryFlag": "WEEK", "expiryCode": 1, "strike": label,
                "drvOptionType": side, "requiredData": FIELDS, "fromDate": day, "toDate": day, "interval": 1}
        why, rows = "", None
        for attempt in (1, 2, 3):
            time.sleep(max(0.0, 3.0 - (time.time() - state["last"])))
            state["last"] = time.time()
            try:
                r = requests.post(URL, json=body, timeout=60, headers={"access-token": auth[0], "client-id": auth[1], "Content-Type": "application/json", "Accept": "application/json"})
                if r.status_code == 200:
                    d = (r.json().get("data") or {}).get("ce" if side == "CALL" else "pe") or {}
                    why = ""
                    keep = []
                    for i, t in enumerate(d.get("timestamp") or []):
                        tm = datetime.fromtimestamp(t, IST)
                        if tm.date().isoformat() == day and "09:15" <= tm.strftime("%H:%M") <= "09:21":
                            keep.append(i)
                    rows = {k: [v[i] for i in keep] for k, v in d.items() if isinstance(v, list) and len(v) == len(d["timestamp"])} if keep else None
                    break
                why = f"HTTP {r.status_code} {str((r.json() or {}).get('errorCode', ''))[:20]}"
            except Exception as e:
                why = "EXC " + type(e).__name__
            time.sleep(60)
            if "401" in why or "403" in why or "901" in why:
                pull_token()
                auth[:] = token()
        with open(OUT / "replies.jsonl", "a") as h:
            h.write(json.dumps({"date": day, "type": side, "offset": off, "why": why if why else ("" if rows else "no opening rows"), "rows": rows}) + "\n")
        state["got" if rows else "bad"] += 1
        state["streak"] = 0 if not why else state["streak"] + 1
        if state["streak"] >= 25:
            raise SystemExit(f"halting: 25 failures in a row, last {why}")
        return rows

    print(f"{len(items)} days planned", flush=True)
    for n, (day, side, atm, sgn) in enumerate(items, 1):
        if time.time() - started > STOP_AFTER_S:
            print("stopping: time limit", flush=True)
            break
        while "18:10" <= datetime.now(IST).strftime("%H:%M") < "18:25":
            time.sleep(60)
        base = get(day, side, 0)
        if base:
            need = {int(round((target - k) / STEP)) for k in base.get("strike", [])[:3] for target in (atm, atm + sgn * OTM)}
            for off in sorted(o for o in need if o != 0 and abs(o) <= 10):
                get(day, side, off)
        if n % 25 == 0:
            print(f"{n}/{len(items)} days, replies {state['got']}, without data {state['bad']}", flush=True)
    print(f"DONE replies {state['got']}, without data {state['bad']}", flush=True)


if __name__ == "__main__":
    main()
