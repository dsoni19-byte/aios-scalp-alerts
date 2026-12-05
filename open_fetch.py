"""Cloud download of 09:15-09:31 option minutes for past days (owner request 2026-12-05, exits up to 09:30). Same token route as nk_fetch.py.
Public repository: NOTHING but counts may be printed; the data leaves only encrypted.
Every rolling offset that ever holds a target strike inside the window is requested, so a strike stays priced when the index moves.
open_plan.json = {"items": [[index, day, "CALL"|"PUT", atm_strike, +1|-1], ...]}. Env PART/PARTS split the list."""
import json, os, time
from datetime import datetime
from pathlib import Path

import requests

from nk_fetch import IST, URL, pull_token, token

FIELDS = ["open", "high", "low", "close", "volume", "strike", "spot"]
INDEX = {"NIFTY": ("13", "WEEK", 50, 100), "BANKNIFTY": ("25", "MONTH", 100, 200)}   # id, expiry flag, strike step, out-of-money points
OUT = Path("out")
STOP_AFTER_S = 335 * 60
LAST = "09:31"
GAP = [1.0]             # seconds between requests (account limit 5/s); falls back to 3 s after any rate-limit reply


def main():
    part, parts = int(os.environ["PART"]), int(os.environ["PARTS"])
    items = json.loads(Path("open_plan.json").read_text())["items"]
    size = -(-len(items) // parts)
    items = items[part * size:(part + 1) * size]
    if os.environ.get("LIMIT", "0") not in ("", "0"):              # trial run
        items = items[:int(os.environ["LIMIT"])]
    OUT.mkdir(exist_ok=True)
    pull_token()
    auth = list(token())
    state = {"last": 0.0, "got": 0, "bad": 0, "streak": 0}
    started = time.time()

    def get(inst, day, side, off):
        sid, flag = INDEX[inst][0], INDEX[inst][1]
        body = {"securityId": sid, "exchangeSegment": "NSE_FNO", "instrument": "OPTIDX", "expiryFlag": flag, "expiryCode": 1,
                "strike": "ATM" if off == 0 else f"ATM{off:+d}", "drvOptionType": side, "requiredData": FIELDS, "fromDate": day, "toDate": day, "interval": 1}
        why, rows = "", None
        for attempt in (1, 2, 3):
            time.sleep(max(0.0, GAP[0] - (time.time() - state["last"])))
            state["last"] = time.time()
            try:
                r = requests.post(URL, json=body, timeout=60, headers={"access-token": auth[0], "client-id": auth[1], "Content-Type": "application/json", "Accept": "application/json"})
                if r.status_code == 200:
                    d = (r.json().get("data") or {}).get("ce" if side == "CALL" else "pe") or {}
                    why = ""
                    keep = []
                    for i, t in enumerate(d.get("timestamp") or []):
                        tm = datetime.fromtimestamp(t, IST)
                        if tm.date().isoformat() == day and "09:15" <= tm.strftime("%H:%M") <= LAST:
                            keep.append(i)
                    rows = {k: [v[i] for i in keep] for k, v in d.items() if isinstance(v, list) and len(v) == len(d["timestamp"])} if keep else None
                    break
                why = f"HTTP {r.status_code} {str((r.json() or {}).get('errorCode', ''))[:20]}"
            except Exception as e:
                why = "EXC " + type(e).__name__
            if "429" in why or "904" in why or "805" in why:
                GAP[0] = 3.0
                state["limited"] = state.get("limited", 0) + 1
            if "401" in why or "403" in why or "DH-901" in why or "DH-906" in why:   # the keeper renews the key; the old one then gets 400 DH-906
                time.sleep(5)
                pull_token()
                auth[:] = token()
            else:
                time.sleep(45)
        with open(OUT / "replies.jsonl", "a") as h:
            h.write(json.dumps({"index": inst, "date": day, "type": side, "offset": off, "why": why if why else ("" if rows else "no opening rows"), "rows": rows}) + "\n")
        state["got" if rows else "bad"] += 1
        state["streak"] = 0 if not why else state["streak"] + 1
        if state["streak"] >= 25:
            raise SystemExit(f"halting: 25 failures in a row, last {why}")
        return rows

    print(f"part {part}: {len(items)} days planned", flush=True)
    done = 0
    for inst, day, side, atm, sgn in items:
        if time.time() - started > STOP_AFTER_S:
            print("stopping: time limit", flush=True)
            break
        while "18:10" <= datetime.now(IST).strftime("%H:%M") < "18:25":
            time.sleep(60)
        step, otm = INDEX[inst][2], INDEX[inst][3]
        base = get(inst, day, side, 0)
        if base:
            need = {int(round((target - k) / step)) for k in base.get("strike", []) for target in (atm, atm + sgn * otm)}
            for off in sorted(o for o in need if o != 0 and abs(o) <= 10):
                get(inst, day, side, off)
        done += 1
        if done % 25 == 0:
            print(f"{done}/{len(items)} days, replies {state['got']}, without data {state['bad']}", flush=True)
    print(f"rate-limit replies {state.get('limited', 0)}", flush=True)
    print(f"DONE days {done}/{len(items)}, replies {state['got']}, without data {state['bad']}", flush=True)


if __name__ == "__main__":
    main()
