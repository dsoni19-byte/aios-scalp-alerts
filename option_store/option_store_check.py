"""Cloud completeness check of the option 1-minute store (D43).  Reads every stored chunk, counts minutes, sends the counts to Telegram.

Expected: every chunk option_store.py can build, every weekday in it that market_holidays.yaml does not list as a holiday, and 375 one-minute rows
09:15-15:29 (or the listed special-session count) for every one of the 42 series.  Zero tolerance: any shortfall without a listed holiday means INCOMPLETE.
A date the exchange announced as a holiday (exchange_published_holidays.yaml, two or more sources) counts as one only when no index has a row that day.
A file whose dates are all listed holidays is not expected.  A weekday with no rows for ANY index and no listed holiday is reported separately as "probably a holiday, not confirmed" and still blocks "complete".
Rows are counted, prices are not judged, except: a row with index price 0 is a false row (INC-20270101-135), counted as missing and reported.  Only dates and counts leave this job.  Full report: asset option_check.json of release option-check.
A message is sent only when the counts differ from the previous report.
"""
import collections
import datetime as dt
import gzip
import json
import os
import shutil
import statistics
import subprocess
import sys
import time

import yaml

from option_store import UNDERLYINGS, alert, chunks, fernet, gh, log, now, stored_assets

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
HERE = os.path.dirname(os.path.abspath(__file__))
# Owner decision D60 (2026-12-10): BSE had no SENSEX option contracts in this window (its expiry list has none from 1 Jul 2021 to 18 May 2023; its daily
# files from 1 Dec 2021 list only SENSEX 50; SENSEX options appear in the file of 15 May 2023).  Evidence: research/sensex_no_options_2026-12-10.
# SENSEX only, whole files inside the window only; a stored file is still checked.
NO_SENSEX_OPTIONS = ("2021-12-01", "2023-05-14")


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


def published_holidays():
    """Dates the exchange announced, known before the day (INC-20261225-122).  Needs two sources; a missing file fails the run."""
    with open(os.path.join(HERE, "exchange_published_holidays.yaml"), encoding="utf-8") as f:
        c = yaml.safe_load(f) or {}
    return {str(h["date"]) for h in c.get("holidays") or [] if len(h.get("sources") or []) >= 2}


def zero_index_rows(series):
    """-> {date: rows whose index price is 0 or empty}."""
    s = series or {}
    return collections.Counter(dt.datetime.fromtimestamp(t, IST).date().isoformat()
                               for t, sp in zip(s.get("timestamp") or [], s.get("spot") or []) if not sp or sp <= 0)


def minutes_by_day(series, specials):
    """-> {date: distinct session minutes present} for one series."""
    got = collections.defaultdict(set)
    times = (series or {}).get("timestamp") or []
    for t, sp in zip(times, (series or {}).get("spot") or [1] * len(times)):
        if not sp or sp <= 0:   # a false row does not fill a minute
            continue
        m = dt.datetime.fromtimestamp(t, IST)
        day, hm = m.date().isoformat(), m.strftime("%H:%M")
        windows, _ = specials.get(day, ([("09:15", "15:29")], 375))
        if any(first <= hm <= last for first, last in windows):
            got[day].add(hm)
    return {d: len(v) for d, v in got.items()}


def conflicting_minutes(series):
    """-> {date: minutes} where one series holds the same minute more than once with different values (Dhan sent such rows for SENSEX 23-25 Sep 2025)."""
    first, bad = {}, collections.defaultdict(set)
    s = series or {}
    for t, row in zip(s.get("timestamp") or [], zip(s.get("close") or [], s.get("strike") or [], s.get("spot") or [])):
        if first.setdefault(t, row) != row:
            bad[dt.datetime.fromtimestamp(t, IST).date().isoformat()].add(t)
    return {d: len(v) for d, v in bad.items()}


def other_index_rows(doc):
    """-> {date: rows} that carry another index's price (Dhan sends them, found 2026-12-10).  All series of a minute share one index price: a row more
    than 2% from the minute's middle value, or a minute more than 10% from the day's middle value, is not this index."""
    at = collections.defaultdict(list)
    for s in doc["series"].values():
        for t, sp in zip((s or {}).get("timestamp") or [], (s or {}).get("spot") or []):
            if sp:
                at[t].append(sp)
    mid = {t: statistics.median(v) for t, v in at.items()}
    days = collections.defaultdict(list)
    for t, v in mid.items():
        days[(t + 19800) // 86400].append(v)
    day_mid = {d: statistics.median(v) for d, v in days.items()}
    bad = collections.Counter()
    for t, values in at.items():
        far = abs(mid[t] / day_mid[(t + 19800) // 86400] - 1) > 0.10
        n = len(values) if far else sum(1 for sp in values if abs(sp / mid[t] - 1) > 0.02)
        if n:
            bad[dt.datetime.fromtimestamp(t, IST).date().isoformat()] += n
    return dict(bad)


def assess(docs, expected_chunks, holidays, specials, published=frozenset()):
    """docs: iterable of stored documents.  expected_chunks: set of (underlying, from, to)."""
    seen, per_day, twice, foreign, other_src, zero = set(), {}, *(collections.Counter() for _ in range(4))
    for doc in docs:
        ul = doc["underlying"]
        seen.add((ul, doc["from"], doc["to"]))
        other_src[ul] += len((doc.get("other_source") or {}).get("rows") or [])   # rows added from another source, never counted as Dhan data
        counts = {k: minutes_by_day(v, specials) for k, v in doc["series"].items()}
        for v in doc["series"].values():
            for day, n in conflicting_minutes(v).items():
                twice[(ul, day)] += n
            for day, n in zero_index_rows(v).items():
                zero[(ul, day)] += n
        for day, n in other_index_rows(doc).items():
            foreign[(ul, day)] += n
        d, end = dt.date.fromisoformat(doc["from"]), dt.date.fromisoformat(doc["to"])
        while d <= end:
            per_day[(ul, d.isoformat())] = [c.get(d.isoformat(), 0) for c in counts.values()]
            d += dt.timedelta(days=1)
    any_rows = {day for (_, day), c in per_day.items() if any(c)}
    holidays = holidays | {d for d in published if d not in any_rows}   # an announced holiday never hides a day that has data
    no_contracts = {x for x in expected_chunks - seen
                    if x[0] == "SENSEX" and NO_SENSEX_OPTIONS[0] <= x[1] and x[2] <= NO_SENSEX_OPTIONS[1]}
    expected_chunks = expected_chunks - no_contracts
    no_file, holiday_only = collections.Counter(), set()
    for ul, lo, hi in expected_chunks - seen:
        d, end = dt.date.fromisoformat(lo), dt.date.fromisoformat(hi)
        days = [(d + dt.timedelta(days=i)).isoformat() for i in range((end - d).days + 1)]
        trading = [x for x in days if x not in holidays]
        no_file[ul] += len(trading)
        if not trading:   # a file for holidays only can never exist, so it is not "unsaved"
            holiday_only.add((ul, lo, hi))
            per_day.update({(ul, x): [] for x in days})
    expected_chunks = expected_chunks - holiday_only
    out = {"expected_chunks": len(expected_chunks), "stored_chunks": len(seen & expected_chunks),
           "not_stored": sorted("_".join(x) for x in expected_chunks - seen),
           "no_contracts": sorted("_".join(x) for x in no_contracts), "indices": {}}
    for ul in UNDERLYINGS:
        r = {"expected_days": 0, "complete_days": 0, "holiday_days": 0, "no_data_any_index": [], "missing_days": [], "short_days": {},
             "expected_rows": 0, "present_rows": 0, "no_file_days": no_file[ul]}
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
        r["conflicting_days"] = {day: n for (u, day), n in sorted(twice.items()) if u == ul}
        r["other_index_days"] = {day: n for (u, day), n in sorted(foreign.items()) if u == ul}
        r["zero_index_days"] = {day: n for (u, day), n in sorted(zero.items()) if u == ul}
        r["other_source_rows"] = other_src[ul]
        out["indices"][ul] = r
    out["complete"] = not out["not_stored"] and all(not (r["no_data_any_index"] or r["missing_days"] or r["short_days"] or r["conflicting_days"]
                                                          or r["other_index_days"] or r["zero_index_days"]) for r in out["indices"].values())
    return out


def message(rep):
    lines = [f"Option price store check: {'COMPLETE' if rep['complete'] else 'NOT COMPLETE'}",
             f"Files saved {rep['stored_chunks']} of {rep['expected_chunks']}"]
    for ul, r in rep["indices"].items():
        gone = r["expected_rows"] - r["present_rows"]
        line = (f"{ul}: {r['holiday_days']} holidays left out. Saved trading days {r['expected_days']}: {r['complete_days']} full, "
                f"{len(r['short_days'])} partly missing. Rows missing {gone} of {r['expected_rows']} ({100 * gone / max(r['expected_rows'], 1):.2f}%).")
        if r["no_file_days"]:
            line += f" Trading days with no file: {r['no_file_days']}."
        if r["missing_days"]:
            line += f" Days with no rows: {len(r['missing_days'])}."
        if r["no_data_any_index"]:
            line += f" Empty days, holiday not confirmed: {len(r['no_data_any_index'])}."
        if r["conflicting_days"]:
            line += f" Minutes with two different prices: {sum(r['conflicting_days'].values())} on {len(r['conflicting_days'])} days."
        if r.get("other_source_rows"):
            line += f" Of the rows present, {r['other_source_rows']} come from another source, not Dhan."
        if r.get("other_index_days"):
            line += f" Wrong rows from another index: {sum(r['other_index_days'].values())} on {len(r['other_index_days'])} days."
        if r.get("zero_index_days"):
            line += f" False rows with index price 0: {sum(r['zero_index_days'].values())} on {len(r['zero_index_days'])} days."
        lines.append(line)
    if rep.get("no_contracts"):
        lines.append(f"Left out: {len(rep['no_contracts'])} SENSEX files before 15 May 2023. BSE had no SENSEX options then, so there is nothing to collect.")
    return "\n".join(lines)


def documents(tags):
    key = fernet()
    for tag in sorted(t for t in tags if t.startswith("option-store-")):
        shutil.rmtree("work", ignore_errors=True)
        for attempt in range(1, 5):   # a brief GitHub error, or a file being replaced, failed whole runs on 6 Dec
            r = gh("release", "download", tag, "-D", "work", "-p", "*.json.gz.enc", "--clobber")
            if not r.returncode:
                break
            err = r.stderr.decode(errors="replace").strip()
            log(f"download {tag} attempt {attempt}: {err[-160:]}")
            if "rate limit" in err.lower():   # asking again before the reset is against GitHub's rule
                raise RuntimeError(f"cannot download {tag}: rate limit")
            if attempt == 4:
                raise RuntimeError(f"cannot download {tag}: " + err[-100:])
            time.sleep(60 * attempt)
        for name in sorted(os.listdir("work")):
            with open(os.path.join("work", name), "rb") as f:
                yield json.loads(gzip.decompress(key.decrypt(f.read())))
    shutil.rmtree("work", ignore_errors=True)


def save_report(tries=4):
    """INC-20261231-129: one refused upload failed a finished five-minute check.  GitHub's own reason is kept in the log."""
    for k in range(1, tries + 1):
        r = gh("release", "upload", "option-check", "option_check.json", "--clobber")
        if not r.returncode:
            return
        err = r.stderr.decode(errors="replace").strip()
        log(f"save attempt {k}: {err[-160:]}")
        if "rate limit" in err.lower():      # same rule as documents(): never ask again before the reset
            raise RuntimeError("cannot save the report: rate limit")
        if k < tries:
            time.sleep(20 * k)
    raise RuntimeError("cannot save the report: " + err[-100:])


def main():
    holidays, specials = calendar()
    names, tags = stored_assets()
    expected = {(ul, lo.isoformat(), hi.isoformat()) for lo, hi in chunks(now().date()) for ul in UNDERLYINGS}
    log(f"checking {len(names)} stored files")
    rep = assess(documents(tags), expected, holidays, specials, published_holidays())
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
    save_report()
    if text != previous:
        alert(text)
    return 0


def limit_status():
    """-> (requests left, reset time in epoch seconds) or None.  Asking this does not count against GitHub's limit."""
    r = gh("api", "rate_limit", "--jq", ".resources.core | [.remaining, .reset] | @tsv")
    try:
        left, reset = r.stdout.decode().split()
        return int(left), int(reset)
    except ValueError:
        return None


def limit_wait(error, status, at):
    """-> seconds to wait for GitHub's hourly limit to reset, or None when the failure is something else."""
    if "rate limit" not in error.lower() and not (status and status[0] == 0):
        return None
    wait = status[1] - at + 60 if status and status[1] > at else 3660
    return int(min(wait, 3660))


def run():
    """One check.  When GitHub's hourly limit is reached: say so, wait for the reset, then check once more."""
    try:
        return main()
    except Exception as e:  # noqa: BLE001
        wait = limit_wait(str(e), limit_status(), time.time())
        if wait is None:
            raise
        again = (now() + dt.timedelta(seconds=wait)).strftime("%H:%M")
        log(f"GitHub's hourly limit is reached, waiting {wait} seconds")
        alert(f"Option store check paused: GitHub's hourly limit is reached. Nothing is lost. It continues by itself at {again} IST.")
        time.sleep(wait)
        return main()


if __name__ == "__main__":
    try:
        sys.exit(run())
    except Exception as e:  # noqa: BLE001 - message only, never data or a token
        log(f"failed: {type(e).__name__}: {str(e)[:150]}")
        alert(f"Option store check failed: {type(e).__name__}")
        sys.exit(1)
