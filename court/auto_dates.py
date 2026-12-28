"""Finds new hearing dates by itself, for every court and DRT case, and saves them in the diary.

Uses only the official eCourtsIndia API and only the free credit: it stops for good at LIMIT rupees or when the
service says the credit is finished. A case is looked up only after its hearing date has passed.
Each lookup takes two runs: one asks the service to fetch fresh court data, a later one reads the answer.
Nothing here may stop the planner, and nothing is printed: the messages go to the owner's private channel.
"""
import re
from datetime import datetime, timedelta

import agent
import app
import date_test as dt

LIMIT = 120.0  # rupees of the Rs 200 free credit; the rest was used by the date tests
READY = timedelta(minutes=10)  # their fresh court data can take this long
GAPS = (1, 2, 4)  # days to wait after a look that found no new date; then the owner is asked
SKIP = ("MSME Council",)  # not online


def due(state, now, force=False):
    """(case, its note) for every case whose date has passed and whose next step is due (all of them when forced)."""
    today, notes = now.date().isoformat(), state.setdefault("cases", {})
    with app.Db() as db:
        cases = [dict(c) for c in agent.active(db)]
    for case in cases:
        if not case["next_date"] or case["next_date"] >= today or case["court_type"] in SKIP:
            continue
        note = notes.get(str(case["id"]))
        if not note or note["for"] != case["next_date"]:
            note = notes[str(case["id"])] = {"for": case["next_date"], "tries": 0, "after": "", "asked": False,
                                             "offered": (note or {}).get("offered", "")}
        if note.get("done") and not note.get("built") and drt_number(case):  # given up before this number could be made
            note.update(done=False, tries=0, after="", asked=False)
        if force or not note.get("done") and note["after"] <= now.isoformat():
            yield case, note


def drt_number(case):
    """The court ID of a DRT III Chandigarh case, made from its type, number and year: OA 474/2024 is DRTC3OA004742024.
    '' for any other case, or when a part is missing."""
    kind, number, year = (str(case[k] or "").strip().upper() for k in ("case_type", "case_no", "case_year"))
    if (case["cnr"] or case["court_type"] != "DRT" or not re.search(r"\bIII\b", case["court_name"] or "")
            or not re.fullmatch(r"[A-Z]{2}", kind) or not re.fullmatch(r"\d{1,5}", number) or not re.fullmatch(r"\d{4}", year)):
        return ""
    return f"DRTC3{kind}{int(number):05d}{year}"


def same_parties(case, data):
    """Both sides' names from the diary must be somewhere in the court record."""
    record = str(data).upper()
    return all(any(w.upper() in record for w in dt.words(case[side])) for side in ("petitioner", "respondent"))


def find(court, case):
    """The case's CNR number, searched by name once and then kept in the diary. '' when it is not certain."""
    if case["cnr"]:
        return case["cnr"].strip().upper()
    row, _ = dt.choose(case, dt.candidates(court, case))
    if not row or not row.get("cnr"):
        return ""
    with app.Db() as db:
        app.update_case(db, case["id"], {"cnr": row["cnr"].strip().upper()})
    return row["cnr"].strip().upper()


def give_up(case, note, why):
    note["done"] = True
    return f"{why}\n{app.label(case)}\nIts date was {agent.show(case['next_date'])}. Please send me the new date.", []


def step(court, diary, case, note, now, force=False):
    """One step for one case. Returns a message for the owner, or None."""
    made = drt_number(case)
    if made:
        note["built"] = True
    cnr = made or find(court, case)
    if not cnr:
        return give_up(case, note, "I cannot find this case online with certainty.")
    if not note["asked"]:
        court.call(f"case/{cnr}/refresh", dt.REFRESH, post=True)
        note.update(asked=True, after=(now + READY).isoformat())
        return None
    data = court.call(f"case/{cnr}", dt.DETAIL).get("courtCaseData") or {}
    new, today = dt.day(data.get("nextHearingDate")), now.date()
    if made and not same_parties(case, data):
        return give_up(case, note, "I cannot find this case online with certainty.")
    if "DISPOS" in str(data.get("caseStatus")).upper():
        return give_up(case, note, "The court record shows this case as decided. I did not close it.")
    if new > today.isoformat() and new != note["offered"]:  # a date the owner has undone is not saved again
        note["offered"] = new
        before = diary.snapshot(case["id"])
        text = diary.carry_out({"do": "date", "case_id": case["id"], "next_date": new, "stage": ""}, today)
        return "New date found by itself\n" + text, [diary.ask({"do": "undo", **before}, "Undo")]
    if force:  # an extra look the owner asked for does not use up the planned ones
        note["asked"] = False
        return None
    note["tries"] += 1
    if note["tries"] > len(GAPS):
        return give_up(case, note, "The court website still shows no new date for this case.")
    note.update(asked=False, after=(now + timedelta(days=GAPS[note["tries"] - 1])).isoformat())
    return None


def run(diary, whole, key, now, keep, send, force=False):
    """Do every step that is due. keep() stores the diary and is always called before a message goes out."""
    state = whole.setdefault("auto", {})
    if state.get("off"):
        return
    dt.LIMIT = LIMIT
    court = dt.Court(key)
    court.spent = state.get("spent", 0.0)
    for case, note in list(due(state, now, force)):
        message = None
        try:
            message = step(court, diary, case, note, now, force)
        except dt.Fault:
            note["faults"], note["failed"] = note.get("faults", 0) + 1, True
            note["after"] = (now + timedelta(hours=6)).isoformat()
            if note["faults"] >= 4:
                message = give_up(case, note, "The date service gave no answer for this case, four times.")
        except app.UserError as problem:
            message = give_up(case, note, str(problem))
        except dt.cp.Stop as problem:
            state["off"] = str(problem)
            message = (f"Automatic dates have stopped: {problem}. Nothing is owed.\n"
                       "Please send me new dates yourself from now on.", [])
        state["spent"] = round(court.spent, 2)
        keep()
        if message:
            send(*message)
        if state.get("off"):
            return


def look_now(diary, whole, key, now, keep, send, wait):
    """The owner asked for an update: look up every overdue case at once. Returns a line that says what happened.
    At most once a day, because each look uses the free credit."""
    state, today = whole.setdefault("auto", {}), now.date().isoformat()
    if not key or state.get("off"):
        return "New dates could not be checked online: " + (state.get("off") or "no key") + "."
    if state.get("looked") == today:
        return "The court records were already checked today."
    cases = [c for c, _ in due(state, now, True)]
    if not cases:
        return "No date has passed, so there was nothing to look up online."
    state["looked"] = today
    for case in cases:  # start from asking for fresh data, whatever step the planned look was at
        state["cases"][str(case["id"])].update(asked=False, failed=False)
    run(diary, whole, key, now, keep, send, True)
    wait()
    run(diary, whole, key, now, keep, send, True)
    if state.get("off"):
        return "New dates could not be checked online: " + state["off"] + "."
    left = [(app.label(c), n.get("failed")) for c, n in due(state, now, True) if any(c["id"] == x["id"] for x in cases)]
    none, failed = ", ".join(c for c, bad in left if not bad), ", ".join(c for c, bad in left if bad)
    return ("Court records checked now." + (f" No new date there yet for: {none}." if none else "")
            + (f" The date service did not answer for: {failed}." if failed else ""))
