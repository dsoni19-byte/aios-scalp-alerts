"""Cloud completeness check of the option 1-minute store (D43).  Reads every stored chunk, counts minutes, sends the counts to Telegram.

Expected: every chunk option_store.py can build, every weekday in it that market_holidays.yaml does not list as a holiday, and 375 one-minute rows
09:15-15:29 (or the listed special-session count) for every one of the 42 series.  Zero tolerance: any shortfall without a listed holiday means INCOMPLETE.
A weekday with no rows for ANY index and no listed holiday is reported separately as "probably a holiday, not confirmed" and still blocks "complete".
Rows are counted, prices are not judged.  Only dates and counts leave this job.  Full report: asset option_check.json of release option-check.
A message is sent only when the counts differ from the previous report.
"""
import collections
import datetime as dt
import gzip
import json
import os
import shutil
import subprocess
import sys

import yaml

from option_store import UNDERLYINGS, alert, chunks, fernet, gh, log, now, stored_assets

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
HERE = os.path.dirname(os.path.abspath(__file__))


def calendar():
    holidays, specials = set(), {}
    for name in ("market_holidays.yaml", "older_calendar.yaml"):   # a missing file must fail the run, never shrink the calendar
        with open(os.path.join(HERE, name), encoding="utf-8") as f:
            c = yaml.safe_load(f) or {}
        holidays |= {str(h["date"]) for h in c.get("holidays") or []}
        for s in c.get("special_sessions") or []:   # "windows" lists the parts of a session that has a break
            windows = s.get("windows") or [[s["first"], s["last"]]]
            specials[str(s["date"])] = ([(a, b) for a, b in windows], int(s["expected_candles"]))
    return holidays, specials


def minutes_by_day(series, specials):
    """-> {date: distinct session minutes present} for one series."""
    got = collections.defaultdict(set)
    for t in (series or {}).get("timestamp") or []:
        m = dt.datetime.fromtimestamp(t, IST)
        day, hm = m.date().isoformat(), m.strftime("%H:%M")
        windows, _ = specials.get(day, ([("09:15", "15:29")], 375))
        if any(first <= hm <= last for first, last in windows):
            got[day].add(hm)
    return {d: len(v) for d, v in got.items()}


def assess(docs, expected_chunks, holidays, specials):
    """docs: iterable of stored documents.  expected_chunks: set of (underlying, from, to)."""
    seen, per_day = set(), {}
    for doc in docs:
        ul = doc["underlying"]
        seen.add((ul, doc["from"], doc["to"]))
        counts = {k: minutes_by_day(v, specials) for k, v in doc["series"].items()}
        d, end = dt.date.fromisoformat(doc["from"]), dt.date.fromisoformat(doc["to"])
        while d <= end:
            per_day[(ul, d.isoformat())] = [c.get(d.isoformat(), 0) for c in counts.values()]
            d += dt.timedelta(days=1)
    any_rows = {day for (_, day), c in per_day.items() if any(c)}
    out = {"expected_chunks": len(expected_chunks), "stored_chunks": len(seen & expected_chunks),
           "not_stored": sorted("_".join(x) for x in expected_chunks - seen), "indices": {}}
    for ul in UNDERLYINGS:
        r = {"expected_days": 0, "complete_days": 0, "holiday_days": 0, "no_data_any_index": [], "missing_days": [], "short_days": {},
             "expected_rows": 0, "present_rows": 0}
        for (u, day), c in sorted(per_day.items()):
            if u != ul:
                continue
            if day in holidays and not any(c):
                r["holiday_days"] += 1
                continue
            want = specials.get(day, ((), 375))[1]
            have = sum(min(n, want) for n in c)
            r["expected_days"] += 1
            r["expected_rows"] += want * len(c)
            r["present_rows"] += have
            if day not in any_rows:
                r["no_data_any_index"].append(day)
            elif not any(c):
                r["missing_days"].append(day)
            elif have < want * len(c):
                r["short_days"][day] = want * len(c) - have
            else:
                r["complete_days"] += 1
        out["indices"][ul] = r
    out["complete"] = not out["not_stored"] and all(not (r["no_data_any_index"] or r["missing_days"] or r["short_days"]) for r in out["indices"].values())
    return out


def message(rep):
    lines = [f"Option price store check: {'COMPLETE' if rep['complete'] else 'NOT COMPLETE'}",
             f"Files saved {rep['stored_chunks']} of {rep['expected_chunks']}"]
    for ul, r in rep["indices"].items():
        lines.append(f"{ul}: days {r['complete_days']} full of {r['expected_days']}; {len(r['short_days'])} partly missing; {len(r['missing_days'])} missing; "
                     f"{len(r['no_data_any_index'])} empty for all indices (holiday not confirmed); rows {r['present_rows']} of {r['expected_rows']}")
    return "\n".join(lines)


def documents(tags):
    key = fernet()
    for tag in sorted(t for t in tags if t.startswith("option-store-")):
        shutil.rmtree("work", ignore_errors=True)
        if gh("release", "download", tag, "-D", "work", "-p", "*.json.gz.enc").returncode:
            raise RuntimeError(f"cannot download {tag}")
        for name in sorted(os.listdir("work")):
            with open(os.path.join("work", name), "rb") as f:
                yield json.loads(gzip.decompress(key.decrypt(f.read())))
    shutil.rmtree("work", ignore_errors=True)


def main():
    holidays, specials = calendar()
    names, tags = stored_assets()
    expected = {(ul, lo.isoformat(), hi.isoformat()) for lo, hi in chunks(now().date()) for ul in UNDERLYINGS}
    log(f"checking {len(names)} stored files")
    rep = assess(documents(tags), expected, holidays, specials)
    text = message(rep)
    log(text)
    old = gh("release", "download", "option-check", "-p", "option_check.json", "-O", "-")
    try:
        previous = json.loads(old.stdout)["message"] if not old.returncode else None
    except Exception:  # noqa: BLE001
        previous = None
    with open("option_check.json", "w", encoding="utf-8") as f:
        json.dump({**rep, "checked_at": now().isoformat(timespec="seconds"), "message": text}, f, indent=1)
    if gh("release", "view", "option-check").returncode:
        subprocess.run(["gh", "release", "create", "option-check", "--title", "option-check", "--notes", "Counts only (D43).", "--latest=false"], check=True)
    if gh("release", "upload", "option-check", "option_check.json", "--clobber").returncode:
        raise RuntimeError("cannot save the report")
    if text != previous:
        alert(text)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001 - message only, never data or a token
        log(f"failed: {type(e).__name__}: {str(e)[:150]}")
        alert(f"Option store check failed: {type(e).__name__}")
        sys.exit(1)
