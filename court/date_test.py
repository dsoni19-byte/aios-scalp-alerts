"""One-time test: can eCourtsIndia supply the owner's next dates? Reads the diary, never changes it.

The result goes only to the owner's private Telegram channel. The public log shows counts, never case details.
Needs ECOURTS_KEY, COURT_BOT_TOKEN, COURT_CHAT_ID. Stops before spending more than LIMIT rupees of the free credit.
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import date
from difflib import SequenceMatcher

import court_planner as cp

BASE = "https://webapi.ecourtsindia.com/api/partner"
LIMIT = 100.0
SEARCH, DETAIL, REFRESH = 0.60, 1.50, 0.15  # published pay-as-you-go prices, rupees
NOISE = set("M S MS PVT PRIVATE LTD LIMITED P CO COMPANY THE AND OF ORS ANR OTHERS ANOTHER INDUSTRIES INDUSTRY".split())
FULL = {"UOI": "UNION INDIA"}


class Fault(Exception):
    """The service failed on one request. Never reported as 'not found'."""


class Court:
    def __init__(self, key):
        self.key, self.spent = key, 0.0

    def call(self, path, price, post=False, patience=45, **query):
        if self.spent + price > LIMIT:
            raise cp.Stop("the spending limit for this test was reached")
        url = f"{BASE}/{path}" + ("?" + urllib.parse.urlencode(query, doseq=True) if query else "")
        request = urllib.request.Request(url, b"" if post else None, {
            "Authorization": f"Bearer {self.key}", "Accept": "application/json", "User-Agent": "court-planner/1.0"})
        self.spent += price  # counted before the call, so a lost answer can never lead to overspending
        try:
            with urllib.request.urlopen(request, timeout=patience) as reply:
                return json.loads(reply.read()).get("data") or {}
        except urllib.error.HTTPError as error:
            if error.code in (401, 402, 403):
                raise cp.Stop({401: "eCourtsIndia did not accept the key", 402: "the free credit is used up",
                               403: "eCourtsIndia refused this account"}[error.code])
            raise Fault(f"error {error.code}")
        except (OSError, ValueError):
            raise Fault("no answer")


def words(name):
    name = FULL.get(name.strip().upper(), name.upper())
    return [w for w in re.findall(r"[A-Z]+", name) if len(w) > 1 and w not in NOISE][:2]


def alike(wanted, parties):
    """Every wanted word is in the parties' names, allowing a small spelling difference."""
    have = re.findall(r"[A-Z]+", " ".join(parties or []).upper())
    return bool(wanted) and all(any(SequenceMatcher(None, w, h).ratio() >= 0.8 for h in have) for w in wanted)


def number(text):
    found = re.findall(r"\d+", str(text or ""))
    return str(int(found[0])) if found else ""


def day(value):
    return str(value or "")[:10]


def is_drt(row):
    return "DRT" in (str(row.get("courtCode")) + str(row.get("cnr"))).upper()


def drt_number(case):
    """The court ID of a DRT III Chandigarh case, made from its type, number and year: OA 12/2020 is DRTC3OA000122020.
    When the stage names an application in the case, like "MA to restore 34/21", the dates are in that one, so it is used.
    '' for any other case, or when a part is missing."""
    kind, number, year = (str(case[k] or "").strip().upper() for k in ("case_type", "case_no", "case_year"))
    inner = re.search(r"\b(MA|IA)\b[^\d/]{0,30}(\d{1,5})\s*/\s*(\d{4}|\d{2})\b", str(case.get("stage") or "").upper())
    if inner:
        kind, number, year = inner[1], inner[2], ("20" + inner[3])[-4:]
    if (case["cnr"] or case["court_type"] != "DRT" or not re.search(r"\bIII\b", case["court_name"] or "")
            or not re.fullmatch(r"[A-Z]{2}", kind) or not re.fullmatch(r"\d{1,5}", number) or not re.fullmatch(r"\d{4}", year)):
        return ""
    return f"DRTC3{kind}{int(number):05d}{year}"


def same_parties(case, data):
    """Both sides' names from the diary must be somewhere in the court record."""
    record = str(data).upper()
    return all(any(w.upper() in record for w in words(case[side])) for side in ("petitioner", "respondent"))


def own_number(row):
    """'number/year' of a found case. DRT rows come without one, but their court ID holds it: DRTC3OA000122020."""
    in_id = re.fullmatch(r"DRT[A-Z0-9]{2}[A-Z]{2}(\d{5})(\d{4})", str(row.get("cnr") or "").upper())
    return row.get("registrationNumber") or (f"{int(in_id[1])}/{in_id[2]}" if in_id else "")


def candidates(court, case):
    one, two = words(case["petitioner"]), words(case["respondent"])
    if not one or not two:
        return []
    tries = (dict(petitioners=" ".join(one), respondents=" ".join(two)),
             dict(petitioners=" ".join(two), respondents=" ".join(one)),
             dict(petitioners=one[0], respondents=two[0], nameMatchMode="fuzzy"))
    for index, query in enumerate(tries):
        rows = court.call("v2/search", SEARCH, pageSize=100, includeFacetCounts="false", **query).get("results") or []
        a, b = (one[:1], two[:1]) if index == 2 else (one, two)
        rows = [r for r in rows if is_drt(r) == (case["court_type"] == "DRT") and (
            alike(a, r.get("petitioners")) and alike(b, r.get("respondents"))
            or alike(b, r.get("petitioners")) and alike(a, r.get("respondents")))]
        if rows:
            return rows
    return []


def choose(case, rows):
    """(the one row that is certainly this case or None, the pending rows it could be)"""
    pending = [r for r in rows if "DISPOS" not in str(r.get("caseStatus")).upper()]
    mine, year = number(case["case_no"]), str(case["case_year"] or "")
    if mine and year:
        same = [r for r in rows if number(own_number(r)) == mine and year in own_number(r)]
        if len(same) == 1:
            return same[0], []
        return None, same or pending
    same = [r for r in pending if day(r.get("nextHearingDate")) == case["next_date"]]
    if len(same) == 1:
        return same[0], []
    return None, same or pending


def latest(court, cnr):
    """The next date after asking the court's own site for fresh data."""
    try:
        court.call(f"case/{cnr}/refresh", REFRESH, post=True)
        time.sleep(WAIT)
    except Fault:
        pass  # their stored copy is still worth reading; its age is shown
    data = court.call(f"case/{cnr}", DETAIL)
    return data.get("courtCaseData") or {}, day((data.get("entityInfo") or {}).get("dateModified"))


WAIT = 12


def show(value):
    try:
        return date.fromisoformat(value).strftime("%d %b %Y")
    except ValueError:
        return "no date"


def check(court, case, today):
    cnr, maybe = (case["cnr"] or "").strip().upper(), []
    made = "" if cnr else drt_number(case)
    if made:
        data, seen = latest(court, made)
        if same_parties(case, data):
            return verdict_for(case, made, data, seen, today)
    if not cnr:
        found, maybe = choose(case, candidates(court, case))
        cnr = found["cnr"] if found else ""
    if not cnr:
        if not maybe:
            return "NOT FOUND", []
        return "NOT SURE", [f"{r.get('cnr')}  {own_number(r) or 'no number'}  next {show(day(r.get('nextHearingDate')))}"
                            for r in maybe[:4]] + ([f"and {len(maybe) - 4} more"] if len(maybe) > 4 else [])
    data, seen = latest(court, cnr)
    if not data:
        return "NOT FOUND", [f"{cnr} gave no answer"]
    return verdict_for(case, cnr, data, seen, today)


def verdict_for(case, cnr, data, seen, today):
    theirs = day(data.get("nextHearingDate"))
    note = [f"{cnr}  (their copy: {show(seen)})"]
    if "DISPOS" in str(data.get("caseStatus")).upper():
        return "SHOWN AS CLOSED", note
    if theirs == case["next_date"]:
        return "SAME DATE", note
    if theirs > case["next_date"] and case["next_date"] < today:
        return "NEW DATE FOUND", note + [f"new date {show(theirs)}"]
    return "DIFFERENT DATE", note + [f"they show {show(theirs)}"]


def main():
    chat = int(os.environ["COURT_CHAT_ID"])
    telegram = cp.Telegram(os.environ["COURT_BOT_TOKEN"].strip(), chat)
    cp.load(telegram.fetch())
    with cp.app.Db() as db:
        cases = [dict(c) for c in db.execute("SELECT * FROM cases WHERE status='active' AND deleted_at='' ORDER BY next_date")]
    today = cp.datetime.now(cp.INDIA).date().isoformat()
    cases = [c for c in cases if c["court_type"] != "MSME Council"]
    court, lines, count, trouble = Court(os.environ["ECOURTS_KEY"].strip()), [], Counter(), ""
    for case in cases:
        try:
            try:
                verdict, notes = check(court, case, today)
            except Fault as problem:
                verdict, notes = "SERVICE FAULT", [str(problem)]
        except cp.Stop as problem:
            trouble = str(problem)
            break
        count[verdict] += 1
        lines.append("\n".join([f"{verdict}: {case['petitioner']} v/s {case['respondent']}",
                                f"   {case['court_type']}, your date {show(case['next_date'])}"] + [f"   {n}" for n in notes]))
    top = [f"Automatic date test: {len(lines)} of {len(cases)} cases checked", *(f"{v}: {n}" for v, n in count.most_common()),
           f"Credit used: at most Rs {court.spent:.2f}", "Your diary was not changed."]
    if trouble:
        top.insert(1, f"Stopped early: {trouble}")
    text = "\n".join(top)
    for line in lines:
        if len(text) + len(line) > 3500:
            cp.agent.send_with(telegram.call, chat, text)
            text = ""
        text += ("\n\n" if text else "") + line
    cp.agent.send_with(telegram.call, chat, text)
    print("result sent;", len(lines), "of", len(cases), "checked;", dict(count))
    if trouble:
        raise cp.Stop(trouble)


if __name__ == "__main__":
    try:
        main()
    except cp.Stop as problem:
        sys.exit(f"stopped: {problem}")
    except Exception as problem:  # the public log must never carry case details
        sys.exit(f"stopped: {type(problem).__name__}")
