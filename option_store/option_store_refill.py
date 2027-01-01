"""Second ask for minutes missing from stored option files (owner 2026-12-07: "make it complete").

For every stored file, each series that is short on a trading day is asked from Dhan again, one day at a time.  Only minutes that were not stored are
added; a stored row is never changed (a different second reply is only counted).  Before a file is replaced its original is kept in release
option-originals-<year>.  Progress and counts: asset refill_state.json of release option-refill.  Minutes Dhan still does not return stay missing.
"""
import collections
import datetime as dt
import gzip
import json
import os
import shutil
import time
from concurrent.futures import ThreadPoolExecutor

from option_store import FIELDS, IST, UNDERLYINGS, WORKERS, alert, fernet, gh, log, now, real_rows, store, stored_assets

STATE_TAG = "option-refill"
COLUMNS = ["timestamp"] + FIELDS


def gh_retry(*args):
    """gh() with waits, for brief GitHub refusals (2026-12-07: one refused save ended a 47 minute run).  A real "not there" answer is returned at once."""
    for attempt, wait in enumerate((30, 120, 300, 0), 1):
        r = gh(*args)
        err = r.stderr.decode(errors="replace").strip()
        if not r.returncode or any(s in err for s in ("release not found", "no assets", "already exists")):
            return r
        log(f"GitHub {args[0]} {args[1]} attempt {attempt} failed: {err[-160:]}")
        time.sleep(wait)
    return r


def state_assets():
    """Saved state files, oldest first; None when the release does not exist.  A listing that fails raises."""
    r = gh_retry("release", "view", STATE_TAG, "--json", "assets", "--jq", ".assets[].name")
    if r.returncode:
        if b"release not found" in r.stderr:
            return None
        raise RuntimeError("cannot read the refill state")
    return sorted(n for n in r.stdout.decode().split() if n.startswith("refill_state"))


def load_state():
    """A missing release or no saved file means a first run.  Anything unreadable raises."""
    empty = {"files": {}, "asked_empty": {}, "finished": None}
    names = state_assets()
    if not names:
        return empty
    r = gh_retry("release", "download", STATE_TAG, "-p", names[-1], "-O", "-")
    if r.returncode:
        raise RuntimeError("cannot read the refill state")
    return {**empty, **json.loads(r.stdout)}


def save_state(state):
    """Each save is a NEW file and old ones are removed only after it is up, so a failed save can never erase progress."""
    names = state_assets()
    if names is None:
        gh_retry("release", "create", STATE_TAG, "--title", STATE_TAG, "--notes", "Counts only (D43).", "--latest=false")
        names = []
    os.makedirs("state", exist_ok=True)
    path = os.path.join("state", f"refill_state_{int(time.time() * 1000)}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f)
    if gh_retry("release", "upload", STATE_TAG, path).returncode:
        raise RuntimeError("cannot save the refill state")
    os.remove(path)
    for old in names[:-1]:   # the previous file stays as a spare
        gh("release", "delete-asset", STATE_TAG, old, "-y")


def short_series(doc, holidays, specials):
    """-> [(series key, day)] where a trading day holds fewer session minutes than expected."""
    from option_store_check import minutes_by_day
    counts = {k: minutes_by_day(v, specials) for k, v in doc["series"].items()}
    d, end, out = dt.date.fromisoformat(doc["from"]), dt.date.fromisoformat(doc["to"]), []
    while d <= end:
        day = d.isoformat()
        d += dt.timedelta(days=1)
        if day in holidays and not any(c.get(day) for c in counts.values()):
            continue
        want = specials.get(day, ((), 375))[1]
        out += [(k, day) for k, c in counts.items() if c.get(day, 0) < want]
    return out


def merge(series, reply, day, specials):
    """-> (series with only the new session minutes added, minutes added, stored minutes the reply now gives differently)."""
    old = {c: list((series or {}).get(c) or []) for c in COLUMNS}
    have = collections.defaultdict(set)   # a stored minute can hold more than one row
    for t, close in zip(old["timestamp"], old["close"]):
        have[t].add(close)
    windows = specials.get(day, ([("09:15", "15:29")], 375))[0]
    added, differs = 0, 0
    for i, t in enumerate(reply.get("timestamp") or []):
        m = dt.datetime.fromtimestamp(t, IST)
        if m.date().isoformat() != day or not any(a <= m.strftime("%H:%M") <= b for a, b in windows):
            continue
        if t in have:
            differs += reply["close"][i] not in have[t]
            continue
        for c in COLUMNS:
            old[c].append(reply[c][i])
        have[t].add(reply["close"][i])
        added += 1
    if not added:
        return series, 0, differs
    order = sorted(range(len(old["timestamp"])), key=old["timestamp"].__getitem__)
    return {c: [old[c][i] for i in order] for c in COLUMNS}, added, differs


def refill_file(dhan, doc, wanted, specials):
    """-> counts, or None when a request failed (the file is then left for a later run)."""
    sid, seg, flag = UNDERLYINGS[doc["underlying"]]

    def one(w):
        side, off = w[0].split("|")
        return dhan.call({"exchangeSegment": seg, "interval": "1", "securityId": sid, "instrument": "OPTIDX", "expiryFlag": flag, "expiryCode": 1,
                          "strike": off, "drvOptionType": "CALL" if side == "ce" else "PUT", "requiredData": FIELDS, "fromDate": w[1], "toDate": w[1]})

    with ThreadPoolExecutor(WORKERS) as pool:
        replies = list(pool.map(one, wanted))
    got = collections.Counter(asked=len(wanted))
    for (key, day), (data, err) in zip(wanted, replies):
        if err:
            log(f"{doc['underlying']} {day} {key} not answered: {err}")
            return None
        d = data.get(key.split("|")[0]) or {}
        n = len(d.get("timestamp") or [])
        if n and any(len(d.get(f) or []) != n for f in FIELDS):
            return None
        d = real_rows(d)[0] if n else d   # a row with index price 0 is a false row: the minute stays missing
        doc["series"][key], added, differs = merge(doc["series"].get(key), d, day, specials)
        got["added"] += added
        got["differs"] += differs
        doc["rows"] += added
    return got


def keep_original(name, path, year, originals):
    tag = f"option-originals-{year}"
    if name in originals.setdefault(tag, set()):
        return
    if gh("release", "view", tag).returncode:
        if gh("release", "create", tag, "--title", tag, "--notes", "Files as first stored, before a second ask added minutes.", "--latest=false").returncode:
            raise RuntimeError(f"cannot create release {tag}")
    r = gh("release", "upload", tag, path)   # no --clobber: an original is never overwritten
    if r.returncode and b"already exists" not in r.stderr:
        raise RuntimeError(f"cannot keep the original of {name}")
    originals[tag].add(name)


def totals(state):
    c = collections.Counter()
    for v in state["files"].values():
        c.update(v)
    return c


def run(dhan, state, deadline, max_files=0):
    """-> True when every stored file has had its second ask."""
    from option_store_check import calendar
    holidays, specials = calendar()
    _, tags = stored_assets()
    originals, done, bad = {}, 0, 0
    for tag in sorted((t for t in tags if t.startswith("option-store-")), reverse=True):
        listing = gh_retry("release", "view", tag, "--json", "assets", "--jq", ".assets[].name")
        if listing.returncode:
            raise RuntimeError(f"cannot list assets of {tag}")
        todo = sorted((n for n in listing.stdout.decode().split() if n not in state["files"]), reverse=True)
        for name in todo:
            if time.monotonic() > deadline or (max_files and done >= max_files):
                save_state(state)
                return False
            shutil.rmtree("refill", ignore_errors=True)
            if gh_retry("release", "download", tag, "-D", "refill", "-p", name, "--clobber").returncode:
                raise RuntimeError(f"cannot download {name}")
            path = os.path.join("refill", name)
            with open(path, "rb") as f:
                doc = json.loads(gzip.decompress(fernet().decrypt(f.read())))
            wanted = short_series(doc, holidays, specials)
            got = refill_file(dhan, doc, wanted, specials) if wanted else collections.Counter(asked=0)
            if got is None:
                bad += 1
                if bad >= 3:
                    log("3 files in a row not answered: stopping the second ask")
                    save_state(state)
                    return False
                continue
            bad = 0
            if got["added"]:
                keep_original(name, path, doc["from"][:4], originals)
                doc.setdefault("refills", []).append({"at": now().isoformat(timespec="seconds"), "added": got["added"]})
                store(name, fernet().encrypt(gzip.compress(json.dumps(doc, separators=(",", ":")).encode())), tag, tags)
            state["files"][name] = {k: int(got[k]) for k in ("asked", "added", "differs")}
            done += 1
            if wanted:
                log(f"{name} asked={got['asked']} added={got['added']} differs={got['differs']}")
            if done % 25 == 0:
                try:
                    save_state(state)
                except RuntimeError as e:   # the next save carries the same progress; the final save still fails loudly
                    log(str(e))
    complete = not any(n not in state["files"] for n in stored_assets()[0])
    if complete and not state["finished"]:
        state["finished"] = now().isoformat(timespec="seconds")
        t = totals(state)
        alert(f"Option price store: asked Dhan again for the missing minutes. {t['added']} minutes recovered from {t['asked']} repeat requests. "
              "Minutes Dhan still does not send stay marked missing.")
    save_state(state)
    t = totals(state)
    log(f"second ask: {len(state['files'])} files done, asked={t['asked']} added={t['added']} differs={t['differs']}")
    return complete
