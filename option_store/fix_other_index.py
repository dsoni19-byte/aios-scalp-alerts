"""Take rows that belong to another index out of the cloud option store (owner 2026-12-10: "rectify the wrong enteries").

Every one of the 42 series of a minute carries the same index price.  A row whose index price is more than 2% from the middle value of its minute,
or whose whole minute is more than 10% from the middle value of its day, is another index's row (Dhan sends them; asking again returns the same).
Such rows are removed, never edited; they then count as missing.  The original file is uploaded to release option-before-index-fix before the stored
file is replaced.

  python fix_other_index.py --test            no network
  python fix_other_index.py <name> ...        show what would change
  python fix_other_index.py --apply <name> ...      or  --apply --list files.txt
Safe to run again: a cleaned file has nothing left to remove.  No network: it waits until it returns.  A stored file lost half way through a
replacement is rebuilt from its kept original.  Key: env TOKEN_ENC_KEY (cloud) or the key file; never printed.
"""
import collections
import datetime as dt
import gzip
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from statistics import median

REPO = "dsoni19-byte/aios-scalp-alerts"
KEY_FILE = r"I:\oi_pulse_oh_bot\config\dhan_cloud_enc.key"
KEEP_TAG = "option-before-index-fix"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def clean(doc):
    """-> {series key: rows removed}.  Changes doc in place."""
    at = collections.defaultdict(list)
    for s in doc["series"].values():
        for t, sp in zip((s or {}).get("timestamp") or [], (s or {}).get("spot") or []):
            if sp:
                at[t].append(sp)
    mid = {t: median(v) for t, v in at.items()}
    days = collections.defaultdict(list)
    for t, v in mid.items():
        days[(t + 19800) // 86400].append(v)
    day_mid = {d: median(v) for d, v in days.items()}
    bad_minute = {t for t, v in mid.items() if abs(v / day_mid[(t + 19800) // 86400] - 1) > 0.10}
    removed = {}
    for key, s in doc["series"].items():
        n = len((s or {}).get("timestamp") or [])
        keep = [i for i in range(n) if not (s["timestamp"][i] in bad_minute
                                            or (s["spot"][i] and abs(s["spot"][i] / mid[s["timestamp"][i]] - 1) > 0.02))]
        if len(keep) < n:
            removed[key] = n - len(keep)
            for c, col in list(s.items()):
                if isinstance(col, list) and len(col) == n:
                    s[c] = [col[i] for i in keep]
    return removed


def test():
    base = 1704167100   # 2 Jan 2024 09:15 IST
    t = [base, base + 60, base + 120]

    def s(spots, closes):
        return {"timestamp": list(t), "spot": spots, "close": closes}
    good = lambda: s([47000.0, 47010.0, 47020.0], [1, 2, 3])
    doc = {"series": {"a": good(), "b": good(), "c": s([21000.0, 47010.0, 21010.0], [9, 8, 7])}}
    assert clean(doc) == {"c": 2}
    assert doc["series"]["c"] == {"timestamp": [t[1]], "spot": [47010.0], "close": [8]} and doc["series"]["a"] == good()
    assert clean(doc) == {}
    lone = {"series": {"a": good(), "c": {"timestamp": [base + 180], "spot": [21000.0], "close": [5]}}}
    assert clean(lone) == {"c": 1} and lone["series"]["c"]["timestamp"] == []
    test_network()
    print("PASS")


def test_network():
    """Eight failures with the network down, then success: gh() must wait them out, not give up after six."""
    calls, net = [], [False] * 3 + [True]
    saved = subprocess.run, time.sleep, globals()["online"]

    def run(*a, **k):
        calls.append(1)
        return subprocess.CompletedProcess(a, 0 if len(calls) > 8 else 1, b"", b"dial tcp: lookup api.github.com: no such host")
    states = []

    def fake_online():
        if not states:
            states.extend(net)
        return states.pop(0)
    subprocess.run, time.sleep, globals()["online"] = run, lambda s: None, fake_online
    try:
        assert gh("release", "view", "x").returncode == 0 and len(calls) == 9
        calls.clear()
        subprocess.run = lambda *a, **k: (calls.append(1), subprocess.CompletedProcess(a, 1, b"", b"HTTP 500"))[1]
        globals()["online"] = lambda: True
        assert gh("release", "view", "x").returncode == 1 and len(calls) == 6   # a real refusal still ends
    finally:
        subprocess.run, time.sleep, globals()["online"] = saved


def online():
    try:
        socket.create_connection(("api.github.com", 443), 10).close()
        return True
    except OSError:
        return False


def gh(*args):
    """Up to 6 real attempts.  Time without a network is waited out and does not use up an attempt."""
    attempt = 0
    while True:
        try:
            r = subprocess.run(["gh", *args, "-R", REPO], capture_output=True, timeout=300)
        except subprocess.TimeoutExpired:
            r = subprocess.CompletedProcess(args, 1, b"", b"timed out")
        if not r.returncode or any(m in r.stderr for m in (b"already exists", b"release not found", b"no assets match")):
            return r
        if not online():
            print("no internet, waiting", flush=True)
            while not online():
                time.sleep(20)
            print("internet back, continuing", flush=True)
            continue
        attempt += 1
        if attempt >= 6:
            return r
        time.sleep(5 * attempt)


def fetch(name, year, folder):
    """The stored file; when it is gone (a replacement broke half way) its kept original."""
    r = gh("release", "download", f"option-store-{year}", "-p", name, "-D", folder)
    path = os.path.join(folder, name)
    if not r.returncode:
        return path
    if b"no assets match" in r.stderr and not gh("release", "download", KEEP_TAG, "-p", name + ".original", "-D", folder).returncode:
        os.replace(path + ".original", path)
        print(f"{name} was missing from the store, rebuilding from the original", flush=True)
        return path
    raise RuntimeError("download failed: " + r.stderr.decode(errors="replace").strip()[-120:])


def main(argv):
    from cryptography.fernet import Fernet
    apply = "--apply" in argv
    if "--list" in argv:
        with open(argv[argv.index("--list") + 1], encoding="utf-8") as f:
            names = f.read().split()
    else:
        names = [a for a in argv if not a.startswith("--")]
    secret = os.environ.get("TOKEN_ENC_KEY", "").strip()
    if not secret:
        with open(KEY_FILE) as f:
            secret = re.search(r"[A-Za-z0-9_\-=]{43,44}", f.read()).group(0)
    key = Fernet(secret.encode())
    if apply and gh("release", "view", KEEP_TAG, "--json", "tagName").returncode:
        if gh("release", "create", KEEP_TAG, "--title", KEEP_TAG, "--notes", "Files as they were before another index's rows were removed.", "--latest=false").returncode:
            raise SystemExit("cannot create the release for originals")
    total, changed, failed, retried = 0, 0, [], set()
    queue = list(names)
    for k, name in enumerate(queue, 1):   # a failed file is appended once and tried again at the end
        year = name.split("_")[1][:4]
        try:
            with tempfile.TemporaryDirectory() as tmp:
                path = fetch(name, year, tmp)
                with open(path, "rb") as f:
                    raw = f.read()
                doc = json.loads(gzip.decompress(key.decrypt(raw)))
                removed = clean(doc)
                n = sum(removed.values())
                if apply and n:
                    keep_as = os.path.join(tmp, name + ".original")
                    with open(keep_as, "wb") as f:
                        f.write(raw)
                    r = gh("release", "upload", KEEP_TAG, keep_as)   # never --clobber: an original is never overwritten
                    if r.returncode and b"already exists" not in r.stderr:
                        raise RuntimeError("cannot keep the original, file left unchanged")
                    doc["rows"] -= n
                    doc.setdefault("corrections", []).append(
                        {"at": dt.datetime.now(IST).isoformat(timespec="seconds"), "other_index_rows_removed": removed, "original_in": KEEP_TAG})
                    with open(path, "wb") as f:
                        f.write(key.encrypt(gzip.compress(json.dumps(doc, separators=(",", ":")).encode())))
                    if gh("release", "upload", f"option-store-{year}", path, "--clobber").returncode:
                        raise RuntimeError(f"SAVE FAILED, restore from {KEEP_TAG}")
                total += n
                changed += bool(n)
                print(f"{k}/{len(queue)} {name} removed {n}" + ("" if apply else " (dry run)"), flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"{k}/{len(queue)} {name} FAILED {e}", flush=True)
            if name in retried:
                failed.append(name)
            else:
                retried.add(name)
                queue.append(name)
    print(f"files changed {changed}, rows {'removed' if apply else 'to remove'} {total}, failed {len(failed)} {failed}")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    test() if "--test" in sys.argv else main(sys.argv[1:])
