"""Exact-contract copy of each trading day, taken while the contracts are still active (owner 'Yes, do both', 2026-12-08; INC-20261208).

Why: the rolling API (the store's source) can leave minutes out or return rows with spot 0.  /v2/charts/intraday gives the same minutes by contract, but Dhan
documents it for ACTIVE instruments only, so it has to be taken before expiry.  Measured for SENSEX 7 Dec 2026: 882 of 882 missing minutes returned.

One file per index and day, <UL>_<day>.contracts.json.gz.enc in release option-contracts-<year>.  The store's own files are not touched.
Days tried: today after 16:00 and the 3 days before.  The two APIs differ by a few ticks (NIFTY and BANKNIFTY, 7 Dec), so a past day is saved only if 95% of
closes are within 3% of the rolling closes of that day: another expiry differs by far more, and can never be saved as the day's contract.  Anything not answered leaves the day unsaved for the next run."""
import datetime as dt
import gzip
import json
import time

import requests

from option_store import IST, UNDERLYINGS, fernet, gh, log, now, store

STEPS = {"BANKNIFTY": 100, "NIFTY": 50, "SENSEX": 100}
API = "https://api.dhan.co/v2/"
CANDLE = ["timestamp", "open", "high", "low", "close", "volume", "open_interest"]
AFTER = dt.time(16, 0)
WIDTH = 13   # strikes beyond the day's ATM range: the store's 10 and a margin of 3


def post(dhan, path, body, pause=0.0):
    """-> (reply, None) or (None, error code).  A failure is never turned into an empty reply."""
    code = "transport"
    for attempt in range(1, 5):
        time.sleep(pause)
        dhan.wait_slot()
        try:
            r = requests.post(API + path, json=body, headers={"access-token": dhan.token, "client-id": dhan.cid}, timeout=60)
            j = r.json()
        except Exception as e:  # noqa: BLE001 - only the type is logged
            code = type(e).__name__
            time.sleep(10 * attempt)
            continue
        if r.status_code == 200 and isinstance(j, dict) and not j.get("errorCode"):
            return j, None
        code = str(j.get("errorCode") or f"HTTP{r.status_code}") if isinstance(j, dict) else f"HTTP{r.status_code}"
        if code in ("DH-905", "DH-907"):
            return None, code
        if code in ("DH-901", "DH-902", "DH-906", "HTTP401", "HTTP403"):
            time.sleep(60 * attempt)
            dhan.load_token()
        else:
            time.sleep(15 * attempt)
    return None, code


def rolling_atm(dhan, ul, day):
    """-> {side: {timestamp: (close, strike)}} from the rolling ATM series, rows with spot 0 left out; None if not answered."""
    sid, seg, flag = UNDERLYINGS[ul]
    out = {}
    for side, kind in (("ce", "CALL"), ("pe", "PUT")):
        data, err = dhan.call({"exchangeSegment": seg, "interval": "1", "securityId": sid, "instrument": "OPTIDX", "expiryFlag": flag, "expiryCode": 1,
                               "strike": "ATM", "drvOptionType": kind, "requiredData": ["close", "strike", "spot"], "fromDate": day, "toDate": day})
        if err:
            return None
        d = data.get(side) or {}
        out[side] = {t: (c, k) for t, c, k, s in zip(d.get("timestamp") or [], d.get("close") or [], d.get("strike") or [], d.get("spot") or []) if s > 0}
    return out


def collect(dhan, ul, day, today):
    """-> (document, None) or (None, reason)."""
    sid, seg, _ = UNDERLYINGS[ul]
    listed, err = post(dhan, "optionchain/expirylist", {"UnderlyingScrip": sid, "UnderlyingSeg": "IDX_I"}, pause=3.5)
    if err:
        return None, err
    expiry = min((x for x in listed.get("data") or [] if x >= day), default=None)
    if not expiry:
        return None, "no active expiry"
    chain, err = post(dhan, "optionchain", {"UnderlyingScrip": sid, "UnderlyingSeg": "IDX_I", "Expiry": expiry}, pause=3.5)
    if err:
        return None, err
    data = chain.get("data") or {}
    ids = {(float(k), side): v[side]["security_id"] for k, v in (data.get("oc") or {}).items() for side in ("ce", "pe") if (v.get(side) or {}).get("security_id")}
    # Dhan (reply #6793495, 2026-12-08): the rolling API is for expired contracts, ask it for finished days only.  Today's strike range comes from the spot price.
    atm = {} if day == today else rolling_atm(dhan, ul, day)
    if atm is None:
        return None, "rolling not answered"
    strikes = [k for side in atm.values() for _, k in side.values()]
    step = STEPS[ul]
    if strikes:
        low, high = min(strikes) - WIDTH * step, max(strikes) + WIDTH * step
    elif day == today and data.get("last_price"):
        mid = round(float(data["last_price"]) / step) * step
        low, high = mid - 2 * WIDTH * step, mid + 2 * WIDTH * step
    else:
        return None, "no rolling rows for the day"
    contracts, empty = {}, []
    for (strike, side), sec in sorted(ids.items()):
        if not low <= strike <= high:
            continue
        reply, err = post(dhan, "charts/intraday", {"securityId": str(sec), "exchangeSegment": seg, "instrument": "OPTIDX", "interval": "1", "oi": True,
                                                    "fromDate": f"{day} 09:00:00", "toDate": f"{day} 15:45:00"})
        if err == "DH-907":   # Dhan's "no data present"
            empty.append(f"{side}|{strike:g}")
            continue
        if err:
            return None, err
        n = len(reply.get("timestamp") or [])
        if not n:
            empty.append(f"{side}|{strike:g}")
            continue
        if any(len(reply.get(c) or []) != n for c in CANDLE[:-1]):
            return None, "field_length_mismatch"
        contracts[f"{side}|{strike:g}"] = {"security_id": str(sec), **{c: reply.get(c) or [] for c in CANDLE}}
    if not contracts:
        return None, "no candles"
    same = near = seen = 0
    for side, rows in atm.items():
        for t, (close, strike) in rows.items():
            c = contracts.get(f"{side}|{strike:g}")
            if c:
                have = dict(zip((int(x) for x in c["timestamp"]), c["close"]))
                if t in have:
                    seen += 1
                    same += abs(have[t] - close) < 1e-6
                    near += abs(have[t] - close) <= 0.03 * close + 0.1
    if day != today and (seen < 100 or near < 0.95 * seen):
        return None, f"not the contract of that day ({near} of {seen} closes near)"
    return {"underlying": ul, "day": day, "expiry": expiry, "source": "dhan /v2/charts/intraday by contract (no iv, no spot)", "interval": 1,
            "fetched_at": now().isoformat(timespec="seconds"), "checked_closes": seen, "matching_closes": same, "near_closes": near, "no_candles": empty, "contracts": contracts}, None


def saved_files():
    r = gh("api", "--paginate", "repos/{owner}/{repo}/releases", "--jq", ".[] | select(.tag_name|startswith(\"option-contracts-\")) | .tag_name")
    if r.returncode:
        raise RuntimeError("cannot list releases")
    names, tags = set(), set(r.stdout.decode().split())
    for tag in tags:
        a = gh("release", "view", tag, "--json", "assets", "--jq", ".assets[].name")
        if a.returncode:
            raise RuntimeError(f"cannot list assets of {tag}")
        names.update(a.stdout.decode().split())
    return names, tags


def days_to_try(t):
    days = [(t.date() - dt.timedelta(days=i)).isoformat() for i in range(0 if t.time() >= AFTER else 1, 4)]
    return [d for d in days if dt.date.fromisoformat(d).weekday() < 5]   # weekend special sessions are not covered


def run(dhan):
    import option_store_budget as b
    dhan.limit = b.HARD   # the copy of a day that is about to expire may use the margin above the store's own budget
    t = now().astimezone(IST)
    today = t.date().isoformat()
    names, tags = saved_files()
    for day in days_to_try(t):
        for ul in UNDERLYINGS:
            name = f"{ul}_{day}.contracts.json.gz.enc"
            if name in names:
                continue
            doc, why = collect(dhan, ul, day, today)
            if doc is None:
                log(f"contracts {ul} {day} not saved: {why}")
                continue
            store(name, fernet().encrypt(gzip.compress(json.dumps(doc, separators=(",", ":")).encode())), f"option-contracts-{day[:4]}", tags)
            rows = sum(len(c["timestamp"]) for c in doc["contracts"].values())
            log(f"contracts {ul} {day} saved: expiry {doc['expiry']}, {len(doc['contracts'])} contracts, {rows} candles, "
                f"{len(doc['no_candles'])} without candles, closes equal {doc['matching_closes']} and within 3% {doc['near_closes']} of {doc['checked_closes']}")
