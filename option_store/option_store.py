"""Option 1-minute price store, built in the cloud (decision D43).

Source: Dhan POST /v2/charts/rollingoption -- NIFTY / SENSEX nearest weekly, BANKNIFTY nearest monthly, CE and PE, strikes ATM-10..ATM+10 as they were
at each minute.  One request covers ONE day (Dhan's documented limit, read 2026-12-07; the day is sent as fromDate and toDate).  The unit of work is a "chunk":
Mon-Tue, Wed-Thu or Fri.  History: Dhan answered for Dec 2021 on 2026-12-04.

Output: one file per underlying and chunk, <UL>_<from>_<to>.json.gz.enc (Fernet, TOKEN_ENC_KEY), stored as an asset of release option-store-<year>.
The reply arrays are kept as returned, except rows with index price 0 (false rows, INC-20270101-135): left out and counted in doc["left_out"].  The list of existing assets IS the progress record, so a re-run never repeats a stored chunk.
A chunk is stored only when every request (42 per day) got a success reply and at least one holds rows; otherwise it is left for a later run.
A stored chunk is NOT a completeness-verified record: check it with option_store_fetch.py.

New days are picked up once they are at least 2 days old (early captures are provisional, INC-34).  Speed (owner, 2026-12-04: collect today): 4 requests
a second, 1.5 on weekdays 08:55-15:45 IST so live jobs keep capacity; a DH-904 reply holds every worker back.  Dhan documents 5 a second, 100,000 a day.  Env: TOKEN_ENC_KEY, GH_TOKEN (this repo, releases), KEEPER_TOKEN (read token.enc), optional TELEGRAM_BOT_TOKEN +
SCALPING_CHAT_ID, MAX_CHUNKS (supervised run), MAX_MINUTES.
"""
import base64
import datetime as dt
import gzip
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import requests

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
URL = "https://api.dhan.co/v2/charts/rollingoption"
UNDERLYINGS = {"BANKNIFTY": (25, "NSE_FNO", "MONTH"), "NIFTY": (13, "NSE_FNO", "WEEK"), "SENSEX": (51, "BSE_FNO", "WEEK")}
OFFSETS = ["ATM"] + [f"ATM{s}{i}" for i in range(1, 11) for s in "+-"]
FIELDS = ["open", "high", "low", "close", "iv", "volume", "strike", "oi", "spot"]
YEARS_BACK, SETTLE_DAYS, WORKERS = 5, 2, 8
GAP_OPEN, GAP_CLOSED = 1 / 1.5, 1 / 4.0
# Saturday / Sunday sessions, each named on an NSE circular (evidence in older_calendar.yaml / market_holidays.yaml)
WEEKEND_SESSIONS = ["2023-11-12", "2024-01-20", "2024-03-02", "2024-05-18", "2025-02-01", "2026-02-01", "2026-11-08"]
KEEPER_PATH = "repos/dsoni19-byte/dhan-token-keeper/contents/state/token.enc"


def now():
    return dt.datetime.now(IST)


def log(msg):
    print(f"{now():%H:%M:%S} {msg}", flush=True)


def fernet():
    from cryptography.fernet import Fernet
    return Fernet(os.environ["TOKEN_ENC_KEY"].strip().encode())


def market_open(t=None):
    t = t or now()
    return t.weekday() < 5 and dt.time(8, 55) <= t.time() <= dt.time(15, 45)


def chunks(today):
    """Newest first: (from, to) for Mon-Tue, Wed-Thu, Fri whose last day is settled and inside the history window."""
    last, first = today - dt.timedelta(days=SETTLE_DAYS), today - dt.timedelta(days=365 * YEARS_BACK - 7)
    for d in sorted((dt.date.fromisoformat(x) for x in WEEKEND_SESSIONS), reverse=True):
        if first <= d <= last:
            yield d, d
    monday = last - dt.timedelta(days=last.weekday())
    while monday >= first:
        for a, b in ((4, 4), (2, 3), (0, 1)):
            lo, hi = monday + dt.timedelta(days=a), monday + dt.timedelta(days=b)
            if first <= lo and hi <= last:
                yield lo, hi
        monday -= dt.timedelta(days=7)


def gh(*args, token="GH_TOKEN"):
    env = {**os.environ, "GH_TOKEN": os.environ.get(token, "")}
    return subprocess.run(["gh", *args], capture_output=True, timeout=300, env=env)


def stored_assets():
    """Names of every stored chunk.  A failed listing raises: it must never read as 'nothing stored'."""
    r = gh("api", "--paginate", "repos/{owner}/{repo}/releases", "--jq", ".[] | select(.tag_name|startswith(\"option-store-\")) | .tag_name")
    if r.returncode:
        why = r.stderr.decode(errors="replace").strip()
        log("cannot list releases, GitHub said: " + why[:500])
        raise RuntimeError("cannot list releases: " + why[:100])
    names, tags = set(), r.stdout.decode().split()
    for tag in tags:
        a = gh("release", "view", tag, "--json", "assets", "--jq", ".assets[].name")
        if a.returncode:
            raise RuntimeError(f"cannot list assets of {tag}")
        names.update(a.stdout.decode().split())
    return names, set(tags)


def store(name, blob, tag, tags):
    if tag not in tags:
        r = gh("release", "create", tag, "--title", tag, "--notes", "Encrypted option 1-minute store (D43). Not for redistribution.", "--latest=false")
        if r.returncode:
            raise RuntimeError(f"cannot create release {tag}")
        tags.add(tag)
    os.makedirs("work", exist_ok=True)
    path = os.path.join("work", name)
    with open(path, "wb") as f:
        f.write(blob)
    for attempt in range(1, 5):   # GitHub limits how fast files can be added
        r = gh("release", "upload", tag, path, "--clobber")
        if not r.returncode:
            break
        time.sleep(120 * attempt)
    os.remove(path)
    if r.returncode:
        raise RuntimeError(f"upload failed for {name}")


class Dhan:
    def __init__(self):
        self.next_slot = 0.0
        self.lock = threading.Lock()
        self.limit = None   # None: the store's daily budget; the contract copy raises it (option_store_budget)
        self.load_token()

    def wait_slot(self):
        import option_store_budget as b
        b.budget.take(self.limit or b.LIMIT)   # every request is counted before it is sent (Dhan: 100,000 a day)
        with self.lock:
            slot = max(time.monotonic(), self.next_slot)
            self.next_slot = slot + (GAP_OPEN if market_open() else GAP_CLOSED)
        time.sleep(max(0.0, slot - time.monotonic()))

    def hold(self, seconds):
        with self.lock:
            self.next_slot = max(self.next_slot, time.monotonic() + seconds)

    def load_token(self):
        r = gh("api", "-H", "Accept: application/vnd.github.raw", KEEPER_PATH, token="KEEPER_TOKEN")
        if r.returncode or not r.stdout:
            raise RuntimeError("cannot read the encrypted Dhan token")
        self.token = fernet().decrypt(r.stdout.strip()).decode().strip()
        p = self.token.split(".")[1]
        self.cid = str(json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4))).get("dhanClientId") or "")

    def call(self, body):
        """-> (data dict, None) on success, (None, error code) after retries.  A failure is never turned into an empty result."""
        code = "transport"
        for attempt in range(1, 5):
            self.wait_slot()
            try:
                r = requests.post(URL, json=body, headers={"access-token": self.token, "client-id": self.cid}, timeout=60)
                j = r.json()
            except Exception as e:  # noqa: BLE001 - only the type is logged
                code = type(e).__name__
                time.sleep(10 * attempt)
                continue
            data = j.get("data") if isinstance(j, dict) else None
            if r.status_code == 200 and isinstance(data, dict) and not j.get("errorCode"):
                return data, None
            code = str(j.get("errorCode") or f"HTTP{r.status_code}") if isinstance(j, dict) else f"HTTP{r.status_code}"
            if code == "DH-905":
                return None, code
            if code in ("DH-901", "DH-902", "DH-906", "HTTP401", "HTTP403"):
                time.sleep(60 * attempt)
                self.load_token()
            elif code in ("DH-904", "HTTP429"):
                self.hold(15 * attempt)
            else:
                time.sleep(15 * attempt)
        return None, code


def real_rows(d):
    """-> (reply arrays without rows whose index price is 0 or empty, rows left out).  Dhan sent such rows for SENSEX on 2026-12-07 with a strike 17,000
    points away.  Call only when every array has the same length."""
    keep = [i for i, sp in enumerate(d.get("spot") or []) if sp and sp > 0]
    out = len(d.get("spot") or []) - len(keep)
    return ({c: [v[i] for i in keep] if v else v for c, v in d.items()} if out else d), out


def fetch_chunk(dhan, ul, lo, hi):
    """-> (document, None) or (None, reason)."""
    sid, seg, flag = UNDERLYINGS[ul]
    series, rows, left_out = {}, 0, 0
    days = [(lo + dt.timedelta(days=i)).isoformat() for i in range((hi - lo).days + 1)]
    wanted = [(off, side, kind, day) for off in OFFSETS for side, kind in (("ce", "CALL"), ("pe", "PUT")) for day in days]

    def one(w):
        return dhan.call({"exchangeSegment": seg, "interval": "1", "securityId": sid, "instrument": "OPTIDX", "expiryFlag": flag, "expiryCode": 1,
                          "strike": w[0], "drvOptionType": w[2], "requiredData": FIELDS, "fromDate": w[3], "toDate": w[3]})

    # the first request goes alone: a rejected or failing chunk then costs one request, not all of them
    first = one(wanted[0])
    if first[1]:
        return None, first[1]
    with ThreadPoolExecutor(WORKERS) as pool:
        replies = [first] + list(pool.map(one, wanted[1:]))
    for (off, side, _, _), (data, err) in zip(wanted, replies):
        if err:
            return None, err
        d = data.get(side) or {}
        n = len(d.get("timestamp") or [])
        if n and any(len(d.get(f) or []) != n for f in FIELDS):
            return None, "field_length_mismatch"
        d, out = real_rows(d) if n else (d, 0)
        n, left_out = n - out, left_out + out
        key = f"{side}|{off}"
        series.setdefault(key, None)
        if n:   # one reply per day, in day order: joined, values untouched
            series[key] = series[key] or {}
            for column, values in d.items():
                series[key].setdefault(column, []).extend(values or [])
        rows += n
    if not rows:
        return None, "no_rows"
    return {"underlying": ul, "from": lo.isoformat(), "to": hi.isoformat(), "expiry_flag": flag, "expiry_code": 1, "interval": 1,
            "fetched_at": now().isoformat(timespec="seconds"), "rows": rows, "series": series,
            **({"left_out": {"index price 0": left_out}} if left_out else {})}, None


def alert(text):
    tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("SCALPING_CHAT_ID")
    if tok and chat:
        try:
            requests.post(f"https://api.telegram.org/bot{tok}/sendMessage", data={"chat_id": chat, "text": text}, timeout=30)
        except Exception as e:  # noqa: BLE001
            log(f"alert failed: {type(e).__name__}")


def main():
    max_chunks, max_minutes = int(os.environ.get("MAX_CHUNKS") or 0), float(os.environ.get("MAX_MINUTES") or 320)
    started = time.monotonic()
    names, tags = stored_assets()
    import option_store_refill as refill
    state, today = refill.load_state(), now().date()
    deadline, refill_files = started + max_minutes * 60, int(os.environ.get("REFILL_FILES") or 0)
    if refill_files:   # supervised run of the second ask only
        refill.run(Dhan(), state, deadline, refill_files)
        return 0
    if not max_chunks:   # first, while recent contracts are still active; a failure here never stops the fill
        try:
            import option_store_contracts as contracts
            contracts.run(Dhan())
        except Exception as e:  # noqa: BLE001
            import option_store_budget as b
            if isinstance(e, b.Spent):
                raise
            log(f"contract copy failed: {type(e).__name__}: {str(e)[:150]}")
            alert(f"Option store: today's exact-contract copy failed ({type(e).__name__}). The hourly run tries again.")
    todo = [(ul, lo, hi) for lo, hi in chunks(today) for ul in UNDERLYINGS if f"{ul}_{lo}_{hi}.json.gz.enc" not in names]
    log(f"stored {len(names)}; not stored {len(todo)}")
    # a chunk older than 30 days that Dhan answered with no rows is asked again weekly, not hourly
    resting = {c for c in todo if (today - c[2]).days > 30
               and (today - dt.date.fromisoformat(state["asked_empty"].get(f"{c[0]}_{c[1]}_{c[2]}") or "2000-01-01")).days < 7}
    log(f"{len(resting)} empty chunks asked within the last 7 days: not asked now")
    todo = [c for c in todo if c not in resting]
    dhan, done, skipped, bad = Dhan(), 0, {}, 0
    through = True   # False when this run stopped before reaching the end of the list
    for ul, lo, hi in todo:
        if time.monotonic() - started > max_minutes * 60 or (max_chunks and done >= max_chunks):
            through = False
            break
        doc, why = fetch_chunk(dhan, ul, lo, hi)
        if doc is None:
            skipped[why] = skipped.get(why, 0) + 1
            log(f"{ul} {lo} {hi} not stored: {why}")
            if why == "no_rows":
                state["asked_empty"][f"{ul}_{lo}_{hi}"] = today.isoformat()
            bad = 0 if why in ("no_rows", "DH-905") else bad + 1
            if bad >= 3:
                if why in ("DH-904", "HTTP429"):   # INC-20261205-81: a rate-limit pause read as a system failure
                    alert("Option price store paused: Dhan said too many requests. Saved files are kept; the hourly run carries on by itself. Nothing for you to do.")
                else:
                    alert(f"Option store stopped: 3 chunks in a row failed ({why}).")
                log("3 failures in a row: stopping")
                return 0 if why in ("DH-904", "HTTP429") else 1   # a rate-limit pause is not a failed run (no failure e-mail)
            continue
        bad = 0
        name = f"{ul}_{lo}_{hi}.json.gz.enc"
        store(name, fernet().encrypt(gzip.compress(json.dumps(doc, separators=(",", ":")).encode())), f"option-store-{lo.year}", tags)
        done += 1
        log(f"{name} rows={doc['rows']}")
    left = len(todo) - done
    log(f"run finished: stored {done}, skipped {skipped}, not yet stored {left}")
    if done and not through and not max_chunks:   # carry straight on in a new run (a job is capped at 6 hours)
        r = gh("workflow", "run", "option-store.yml")
        log(f"next run requested rc={r.returncode}")
    refill.save_state(state)
    if through and not max_chunks:   # time left in this job goes to the second ask for missing minutes
        before = len(state["files"])
        complete = refill.run(dhan, state, deadline)
        if len(state["files"]) > before:
            done += 1
            if not complete:
                r = gh("workflow", "run", "option-store.yml")
                log(f"next run requested rc={r.returncode}")
    if done and through and not max_chunks:
        r = gh("workflow", "run", "option-store-check.yml")
        log(f"completeness check requested rc={r.returncode}")
    return 0


def entry():
    import option_store_budget as b
    try:
        return main()
    except b.Spent as e:   # Dhan allows 100,000 requests a day; the store stops earlier and carries on after midnight (IST)
        log(f"daily request budget used up: {e}")
        if b.budget.first_alert():
            alert(f"Option price store paused for today: {b.budget.used} Dhan requests used (Dhan allows 100,000 a day). Saved files are kept; it carries on after midnight by itself. Nothing for you to do.")
        return 0   # not a failed run (no failure e-mail)
    finally:
        try:
            b.budget.flush()
        except Exception as e:  # noqa: BLE001
            log(f"request count not flushed: {type(e).__name__}")


if __name__ == "__main__":
    try:
        sys.exit(entry())
    except Exception as e:  # noqa: BLE001 - message only, never a request or token
        log(f"failed: {type(e).__name__}: {str(e)[:150]}")
        alert(f"Option store run failed: {type(e).__name__}")
        sys.exit(1)
