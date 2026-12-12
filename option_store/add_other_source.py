"""Add minutes that Dhan did not serve to the cloud option store, taken from another source and marked as such (owner "Yes, add them", 2026-12-12).

Source: Hugging Face dataset thetrademarkk/india-index-options-1m, commit 0f4800e43e6f96cec0794369d78eb4d3c4211ef5 (CC BY-NC 4.0, unofficial).  6,035 rows
that exist there and not in the store, each checked to be absent from its series.  Added rows are ALTERNATE-SOURCE: never counted as validated, always
listed in doc["other_source"]["rows"] as [series, timestamp].  iv is null (the source has none); spot is the middle spot of the same minute in the same
file; open interest comes from the source.  A stored row is never changed; a minute already stored is never added again.  The original file goes to
release option-before-source-fill before the stored file is replaced.

  python add_other_source.py --test                    no network
  python add_other_source.py [--apply] [--source hf|upstox] [names ...]     all files in the rows file when no name is given; dry run without --apply
Safe to run again: a file that already holds its rows adds nothing.  Key: env TOKEN_ENC_KEY (cloud) or the key file; never printed.
"""
import bisect
import collections
import csv
import datetime as dt
import gzip
import io
import json
import os
import re
import sys
import tempfile
from statistics import median

from fix_other_index import KEY_FILE, gh   # same helpers: waits out a network outage, retries real failures

KEEP_TAG = "option-before-source-fill"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
HERE = os.path.dirname(os.path.abspath(__file__))
SOURCES = {"hf": "huggingface thetrademarkk/india-index-options-1m @0f4800e43e6f96cec0794369d78eb4d3c4211ef5 (CC BY-NC 4.0, unofficial)",
           "upstox": "huggingface rissin/nse-options-intraday @8f7739cab3f38abdcbc6332a6d0a83e1341326e3 (Upstox expired-API candles, licence other, unofficial)"}
COLUMNS = ["iv", "oi", "strike", "spot", "open", "high", "low", "close", "volume", "timestamp"]


def series_key(side, offset):
    return f"{side}|ATM" + (f"{offset:+d}" if offset else "")


def add_rows(doc, rows, label="hf"):
    """rows: dicts with side, offset, epoch, strike, open, high, low, close, volume, oi.  -> (added, skipped {reason: count}).  Changes doc in place."""
    at = collections.defaultdict(list)
    for s in doc["series"].values():
        for t, sp in zip((s or {}).get("timestamp") or [], (s or {}).get("spot") or []):
            if sp:
                at[t].append(sp)
    mid = {t: median(v) for t, v in at.items()}
    added, skipped, record = 0, collections.Counter(), []
    for r in rows:
        key, t = series_key(r["side"], int(r["offset"])), int(r["epoch"])
        s = doc["series"].get(key)
        if key not in doc["series"] or not s:
            s = doc["series"][key] = {c: [] for c in COLUMNS}
        ts = s["timestamp"]
        if t in set(ts):
            skipped["already stored"] += 1
            continue
        if t not in mid:
            skipped["no spot in that minute"] += 1
            continue
        value = {"iv": None, "oi": float(r["oi"]), "strike": float(r["strike"]), "spot": mid[t], "open": float(r["open"]), "high": float(r["high"]),
                 "low": float(r["low"]), "close": float(r["close"]), "volume": float(r["volume"]), "timestamp": t}
        at_i = bisect.bisect(ts, t)
        n = len(ts)
        for c in [c for c, col in s.items() if isinstance(col, list) and len(col) == n]:
            s[c].insert(at_i, value.get(c))
        added += 1
        record.append([key, t] if label == "hf" else [key, t, label])
    if added:
        doc["rows"] += added
        meta = doc.setdefault("other_source", {"source": SOURCES["hf"], "rows": []})
        if label != "hf":
            meta.setdefault("also", {})[label] = SOURCES[label]
        meta["rows"] += record
    return added, dict(skipped)


def read_rows(path):
    from cryptography.fernet import Fernet
    key = Fernet(secret().encode())
    text = key.decrypt(open(path, "rb").read()).decode()
    by_file = collections.defaultdict(list)
    for r in csv.DictReader(io.StringIO(text)):
        by_file[r["store_file"]].append(r)
    return by_file


def secret():
    s = os.environ.get("TOKEN_ENC_KEY", "").strip()
    if not s:
        with open(KEY_FILE) as f:
            s = re.search(r"[A-Za-z0-9_\-=]{43,44}", f.read()).group(0)
    return s


def test():
    base = 1704167100   # 2 Jan 2024 09:15 IST

    def s(ts, closes):
        return {"iv": [1.0] * len(ts), "oi": [5.0] * len(ts), "strike": [47000.0] * len(ts), "spot": [47000.0 + i for i in range(len(ts))],
                "open": list(closes), "high": list(closes), "low": list(closes), "close": list(closes), "volume": [1.0] * len(ts), "timestamp": ts}
    doc = {"rows": 5, "series": {"ce|ATM": s([base, base + 60, base + 180], [1.0, 2.0, 4.0]), "pe|ATM": s([base + 120, base + 180], [7.0, 8.0]), "ce|ATM+3": None}}
    row = lambda side, off, t: {"side": side, "offset": str(off), "epoch": str(t), "strike": "47300", "open": "9", "high": "10", "low": "8", "close": "9.5",
                                "volume": "11", "oi": "12"}
    got = add_rows(doc, [row("ce", 0, base + 120), row("ce", 3, base + 60), row("ce", 0, base + 60), row("pe", -2, base + 9999)])
    assert got == (2, {"already stored": 1, "no spot in that minute": 1}), got
    ce = doc["series"]["ce|ATM"]
    assert ce["timestamp"] == [base, base + 60, base + 120, base + 180] and ce["close"] == [1.0, 2.0, 9.5, 4.0], ce
    assert all(len(v) == 4 for v in ce.values()) and ce["iv"][2] is None and ce["oi"][2] == 12.0 and ce["spot"][2] == 47000.0   # the only spot at that minute: pe|ATM, first row
    new = doc["series"]["ce|ATM+3"]
    assert new["timestamp"] == [base + 60] and new["close"] == [9.5] and all(len(v) == 1 for v in new.values())
    assert doc["rows"] == 7 and doc["other_source"]["rows"] == [["ce|ATM", base + 120], ["ce|ATM+3", base + 60]]
    before = json.dumps(doc, sort_keys=True)
    assert add_rows(doc, [row("ce", 0, base + 120), row("ce", 3, base + 60)])[0] == 0 and json.dumps(doc, sort_keys=True) == before   # run again: nothing
    assert series_key("pe", -2) == "pe|ATM-2" and series_key("ce", 0) == "ce|ATM" and series_key("ce", 10) == "ce|ATM+10"
    print("PASS")


def main(argv):
    from cryptography.fernet import Fernet
    apply = "--apply" in argv
    label = argv[argv.index("--source") + 1] if "--source" in argv else "hf"
    keep = KEEP_TAG if label == "hf" else f"{KEEP_TAG}-{label}"   # one release of originals per source
    by_file = read_rows(os.path.join(HERE, "other_source_rows.csv.enc" if label == "hf" else f"other_source_rows_{label}.csv.enc"))
    names = [a for a in argv if not a.startswith("--") and a != label] or sorted(by_file)
    key = Fernet(secret().encode())
    if apply and gh("release", "view", keep, "--json", "tagName").returncode:
        if gh("release", "create", keep, "--title", keep, "--notes", "Files as they were before rows from another source were added.", "--latest=false").returncode:
            raise SystemExit("cannot create the release for originals")
    total, failed, queue, retried = 0, [], list(names), set()
    for k, name in enumerate(queue, 1):
        year = name.split("_")[1][:4]
        try:
            with tempfile.TemporaryDirectory() as tmp:
                r = gh("release", "download", f"option-store-{year}", "-p", name, "-D", tmp)
                path = os.path.join(tmp, name)
                if r.returncode and b"no assets match" in r.stderr and not gh("release", "download", keep, "-p", name + ".original", "-D", tmp).returncode:
                    os.replace(path + ".original", path)   # a replacement broke half way: rebuild from the kept original
                elif r.returncode:
                    raise RuntimeError("download failed: " + r.stderr.decode(errors="replace").strip()[-120:])
                with open(path, "rb") as f:
                    raw = f.read()
                doc = json.loads(gzip.decompress(key.decrypt(raw)))
                added, skipped = add_rows(doc, by_file[name], label)
                if apply and added:
                    keep_as = os.path.join(tmp, name + ".original")
                    with open(keep_as, "wb") as f:
                        f.write(raw)
                    r = gh("release", "upload", keep, keep_as)   # never --clobber: an original is never overwritten
                    if r.returncode and b"already exists" not in r.stderr:
                        raise RuntimeError("cannot keep the original, file left unchanged")
                    doc.setdefault("corrections", []).append({"at": dt.datetime.now(IST).isoformat(timespec="seconds"), "other_source_rows_added": added, "source": label, "original_in": keep})
                    with open(path, "wb") as f:
                        f.write(key.encrypt(gzip.compress(json.dumps(doc, separators=(",", ":")).encode())))
                    if gh("release", "upload", f"option-store-{year}", path, "--clobber").returncode:
                        raise RuntimeError(f"SAVE FAILED, restore from {keep}")
                total += added
                print(f"{k}/{len(queue)} {name} added {added} of {len(by_file[name])} {skipped or ''}" + ("" if apply else " (dry run)"), flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"{k}/{len(queue)} {name} FAILED {e}", flush=True)
            if name in retried:
                failed.append(name)
            else:
                retried.add(name)
                queue.append(name)
    print(f"rows {'added' if apply else 'to add'} {total}, failed {len(failed)} {failed}")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    if "--test" in sys.argv:
        test()
    else:
        main(sys.argv[1:])
