"""Court diary agent: answers the owner's Telegram messages from the diary on this computer.

python agent.py --connect   one-time setup (asks for the bot token, then links one phone)
pythonw agent.py            runs in the background

Only the linked chat is answered. Nothing is changed in the diary until the owner presses a button.
"""
import getpass
import json
import re
import secrets
import socket
import sys
import time
import traceback
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta

import app
import parsers

CONFIG = app.DATA / "agent_config.json"
STATE = app.DATA / "agent_state.json"
MORNING, EVENING = 7, 18
FILLER = set("next new date dates hearing of for is to on in at the case cases my me show tell what when set change update "
             "and please ki ka ke ko hai kab agli tarikh details detail status v vs s ms".split())
HELP = """Send me a message like these:

update my list - look for new dates and send a fresh list
today / tomorrow / week
12 Jan - the cases on that day
all - every active case
past - dates that have passed
Sharma - find a case by name or number
Sharma 12 Feb - set the next date
Sharma 12 Feb arguments - also set the purpose
close Sharma - mark a case closed
add Ram v Shyam 12 Feb - add a case
CNR PBXX010000012020 Sharma - save the CNR number of a case
details PBXX010000012020 - parties, advocates, hearings and orders of any case

You can also forward an eCourts SMS here.

I read messages at 7 and 37 minutes past every hour, about 6:37 am to 10:37 pm. For 2 minutes after I answer, I answer at once."""


def load(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def store(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)


def show(day):
    return f"{date.fromisoformat(day):%a %d %b %Y}" if day else "no date"


# ---------- understanding a message ----------
MONTH = "jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec"
DATE = re.compile(rf"\b(\d{{4}}-\d{{1,2}}-\d{{1,2}}|\d{{1,2}}[-/.]\d{{1,2}}[-/.](?:\d{{4}}|\d{{2}})\b|"
                  rf"\d{{1,2}}(?:st|nd|rd|th)?[ -]*(?:{MONTH})[a-z]*\.?(?:[ ,-]*(?:20\d{{2}}|\d{{2}}(?![\d:])))?|\d{{1,2}}/\d{{1,2}}(?![/\d])|today|tomorrow)\b", re.I)


def read_date(words, today):
    words = words.lower().strip()
    if words in ("today", "tomorrow"):
        return (today + timedelta(days=words == "tomorrow")).isoformat()
    full = parsers.parse_date(words)
    if full:
        return full
    # No year given: take the next time this day comes.
    for year in (today.year, today.year + 1):
        full = parsers.parse_date(re.sub(r"[ .,-]+$", "", words) + ("/" if "/" in words else " ") + str(year))
        if full and full >= today.isoformat():
            return full
    return ""


def find_date(message, today):
    """The date in a message as (iso, text before, text after). A date written after 'next' wins (court SMS)."""
    hits = [(m, read_date(m[1], today)) for m in DATE.finditer(message)]
    hits = [(m, d) for m, d in hits if d]
    if not hits:
        return "", message, ""
    after_next = re.search(r"\bnext\b[^\d]{0,40}date|\bnext\b\s+(?:hearing|listed)", message, re.I)
    best = next((h for h in hits if after_next and h[0].start() >= after_next.start()), hits[0])
    return best[1], message[:best[0].start()], message[best[0].end():]


def words_of(value):
    return [w for w in re.findall(r"[a-z0-9]+", value.lower()) if w not in FILLER]


def active(db, closed=False):
    return db.execute("SELECT * FROM cases WHERE deleted_at=''" + ("" if closed else " AND status='active'")
                      + " ORDER BY next_date='', next_date, id").fetchall()


def search(db, value, closed=False):
    cases, wanted = active(db, closed), words_of(value)
    exact = [c for c in cases if c["cnr"] and c["cnr"] in value.upper()]
    if exact or not wanted:
        return exact
    text = {c["id"]: " ".join(words_of(" ".join((app.label(c), c["client_name"], c["court_type"], c["court_name"])))) for c in cases}
    numbered = [c for c in cases if c["case_no"] and c["case_year"]
                and re.search(rf"\b{re.escape(c['case_no'])}\s*[/-]\s*{c['case_year']}\b", value)]
    return numbered or [c for c in cases if all(w in text[c["id"]] for w in wanted)]


def line(c):
    place = " ".join(x for x in (c["court_type"], c["court_name"], c["court_room"] and "Room " + c["court_room"]) if x)
    return "\n   ".join(x for x in (app.label(c), place, c["stage"]) if x)


def listing(title, cases, dates=False):
    if not cases:
        return f"{title}\nNo cases."
    out, last = [title], None
    for c in cases:
        if dates and c["next_date"] != last:
            out.append("\n" + show(c["next_date"]))
            last = c["next_date"]
        out.append("- " + line(c))
    return "\n".join(out)


def between(db, first, last):
    return [c for c in active(db) if first <= c["next_date"] <= last]


class Agent:
    def __init__(self, state, instant=False):
        self.state, self.instant = state, instant  # instant: a clear request is saved at once, with an Undo button

    def ask(self, op, button):
        """Remember a change and give back the button that carries it out."""
        waiting = self.state.setdefault("waiting", {})
        key = secrets.token_hex(4)
        waiting[key] = op
        for old in list(waiting)[:-60]:
            del waiting[old]
        return [{"text": button[:60], "callback_data": key}]

    def pick(self, cases, question, op, verb):
        if not cases:
            return "I could not find that case among the active cases. Send part of a party name or the case number.", []
        if len(cases) > 8:
            return f"{len(cases)} cases match. Please add another word from the party name.", []
        if len(cases) == 1:
            c = cases[0]
            if self.instant:
                return {**op, "case_id": c["id"]}
            return (f"{question}\n\n{line(c)}\nDate in the diary now: {show(c['next_date'])}",
                    [self.ask({**op, "case_id": c["id"]}, verb), self.ask({"do": "cancel"}, "Cancel")])
        return (listing(question + "\n\nWhich case?", cases),
                [self.ask({**op, "case_id": c["id"]}, app.label(c)) for c in cases] + [self.ask({"do": "cancel"}, "Cancel")])

    def reply(self, message, today=None):
        """One message in, (answer, button rows) out. Changes a case only in instant mode, and then offers Undo."""
        result = self.read(message, today)
        if isinstance(result, dict):
            before = self.snapshot(result.get("case_id"))
            done = self.carry_out(result, today)
            return done, [self.ask({"do": "undo", **before, **({"case_id": self.added} if result["do"] == "add" else {})}, "Undo")]
        return result

    def snapshot(self, case_id):
        with app.Db() as db:
            last = db.execute("SELECT coalesce(max(id),0) FROM hearings").fetchone()[0]
            old = dict(app.case_row(db, case_id)) if case_id else None
        return {"case_id": case_id, "last": last, "old": old and {k: old[k] for k in ("next_date", "stage", "status", "cnr")}}

    def read(self, message, today=None):
        today = today or date.today()
        message = message.strip()
        low = re.sub(r"[^\w ]", "", message.lower()).strip()
        day, before, after = find_date(message, today)
        with app.Db() as db:
            if low in ("", "start", "help", "hi", "hello", "menu"):
                return HELP, []
            if low in ("week", "this week", "next week"):
                return listing("Next 7 days", between(db, today.isoformat(), (today + timedelta(days=7)).isoformat()), True), []
            if low in ("all", "list", "cases", "all cases", "upcoming"):
                return listing("All active cases", active(db), True), []
            if low in ("past", "overdue", "pending") or (re.search(r"\bupdate\b|\bnext dates?\b|\bnew dates?\b", low) and not day and not words_of(message)):
                past = [c for c in active(db) if c["next_date"] < today.isoformat()]
                return (listing("Date has passed, new date needed", past, True)
                        + "\n\nTo enter a date, send part of the party name and the new date, like: Sharma 12 Feb"), []
            closing = re.match(r"(?i)\s*(?:close|closed|dispose|disposed|decided)\s+(.+)", message)
            if closing:
                return self.pick(search(db, closing[1]), "Mark this case closed?", {"do": "close"}, "Yes, close it")
            number = re.match(r"(?i)\s*cnr\b[\s:]*([a-z]{4}[a-z0-9]{2}\d{10})\s+(.+)", message)
            if number:
                cnr = number[1].upper()
                other = [c for c in active(db) if c["cnr"] == cnr]
                if other:
                    return f"That CNR number is already saved for {app.label(other[0])}.", []
                return self.pick(search(db, number[2]), f"Save CNR {cnr}?", {"do": "cnr", "cnr": cnr}, "Yes, save it")
            adding = re.match(r"(?i)\s*add\s+(.+)", message, re.S)
            if adding:
                _, names, stage = find_date(adding[1], today)
                left, right = parsers.split_parties(re.sub(r"(?i)\s+v\.?\s+", " vs ", names))
                if not left:
                    return "Send it like this: add Ram v Shyam 12 Feb", []
                op = {"do": "add", "petitioner": left, "respondent": right, "next_date": day, "stage": stage.strip(" ,.-")}
                if self.instant:
                    return op
                return (f"Add this case?\n\n{left}{' v/s ' + right if right else ''}\nNext date: {show(day)}",
                        [self.ask(op, "Yes, add it"), self.ask({"do": "cancel"}, "Cancel")])
            if not day:
                found = search(db, message) or search(db, message, closed=True)
                if not found:
                    return "I could not find that. Send 'help' to see what I understand.", []
                if len(found) > 15:
                    return f"{len(found)} cases match. Please add another word.", []
                return "\n\n".join(f"{line(c)}\nNext date: {'closed' if c['status'] != 'active' else show(c['next_date'])}" for c in found), []
            if not words_of(before) and not words_of(after):
                return listing(show(day), between(db, day, day)), []
            # "Sharma 12 Feb arguments" or "12 Feb Sharma" or a whole court SMS.
            found, stage = search(db, before), after
            if not found:
                found, stage = search(db, after) or search(db, message), ""
            if day <= today.isoformat():
                return f"{show(day)} is not a future date. The next date must be after today.", []
            stage = re.sub(r"(?i)^(?:for|purpose)\s+", "", stage.strip(" ,.-\n"))
            stage = stage if len(stage) <= 60 and "\n" not in stage else ""
            question = f"Set the next date to {show(day)}" + (f", for {stage}" if stage else "") + "?"
            return self.pick(found, question, {"do": "date", "next_date": day, "stage": stage}, "Yes, save it")

    def press(self, key, today=None):
        """Carry out a button. Each button works once."""
        op = self.state.get("waiting", {}).pop(key, None)
        if not op:
            return "That button was already used or is too old. Please send the message again."
        if op["do"] == "cancel":
            return "Cancelled. Nothing was changed."
        return self.carry_out(op, today)

    def carry_out(self, op, today=None):
        today = (today or date.today()).isoformat()
        with app.Db() as db:
            if op["do"] == "undo":
                app.update_case(db, op["case_id"], op["old"] or {"deleted_at": app.now()})
                db.execute("DELETE FROM hearings WHERE case_id=? AND id>?", (op["case_id"], op["last"]))
                case = app.case_row(db, op["case_id"])
                return f"Undone: {app.label(case)}" + ("" if case["deleted_at"] else f"\nNext date: {show(case['next_date'])}")
            if op["do"] == "add":
                self.added = app.save_case(db, {k: op[k] for k in ("petitioner", "respondent", "next_date", "stage")})["id"]
                return f"Added: {op['petitioner']}{' v/s ' + op['respondent'] if op['respondent'] else ''}, {show(op['next_date'])}"
            case = app.case_row(db, op["case_id"])
            if case["deleted_at"] or case["status"] != "active":
                raise app.UserError("This case is no longer active, so nothing was changed.")
            if op["do"] == "cnr":
                app.update_case(db, case["id"], {"cnr": op["cnr"]})
                return f"Saved: {app.label(case)}\nCNR: {op['cnr']}\nI will look up its new dates with this number."
            if op["do"] == "date" and case["next_date"] == op["next_date"] and op["stage"] in ("", case["stage"]):
                return f"Already saved: {app.label(case)}\nNext date: {show(case['next_date'])}"
            held = case["next_date"] if case["next_date"] and case["next_date"] <= today else ""
            if op["do"] == "close":
                app.save_hearing(db, {"case_id": case["id"], "date": held or today, "purpose": case["stage"], "disposed": True})
                return f"Closed: {app.label(case)}"
            if op["next_date"] <= today:
                raise app.UserError("That date has passed, so nothing was changed.")
            if held:
                app.save_hearing(db, {"case_id": case["id"], "date": held, "purpose": case["stage"],
                                      "next_date": op["next_date"], "stage": op["stage"]})
            else:  # the old date has not come yet (or there was none): this is a correction, not a hearing
                app.update_case(db, case["id"], {"next_date": op["next_date"], **({"stage": op["stage"]} if op["stage"] else {})})
            saved = app.case_row(db, case["id"])["next_date"]
            if saved != op["next_date"]:
                raise app.UserError("The date could not be saved. Please enter it in the diary on the computer.")
            return f"Saved: {app.label(case)}\nNext date: {show(saved)}"

    def reminder(self, clock):
        """The list due now, or None. Evening covers tomorrow and the week, in case the computer is off next day."""
        today = clock.date()
        slot = "evening" if clock.hour >= EVENING else "morning" if clock.hour >= MORNING else None
        if not slot or self.state.get(slot) == today.isoformat():
            return None
        with app.Db() as db:
            if slot == "morning":
                body = listing(f"Today, {show(today.isoformat())}", between(db, today.isoformat(), today.isoformat()))
            else:
                first, week = today + timedelta(days=1), today + timedelta(days=7)
                body = listing("Next 7 days", between(db, first.isoformat(), week.isoformat()), True)
            past = [c for c in active(db) if c["next_date"] and c["next_date"] < today.isoformat()]
            if past:
                body += "\n\n" + listing("Date has passed, new date needed", past, True)
        return slot, body


# ---------- Telegram ----------
def call(token, method, wait=20, **data):
    request = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}", json.dumps(data).encode(),
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=wait) as reply:
        return json.load(reply)["result"]


def send(token, chat, body, buttons=()):
    send_with(lambda method, **data: call(token, method, **data), chat, body, buttons)


def send_with(api, chat, body, buttons=()):
    parts = [""]
    for row in body.split("\n"):
        if len(parts[-1]) + len(row) > 3800:
            parts.append("")
        parts[-1] += row[:3500] + "\n"
    for i, part in enumerate(parts):
        extra = {"reply_markup": {"inline_keyboard": list(buttons)}} if buttons and i == len(parts) - 1 else {}
        api("sendMessage", chat_id=chat, text=part.strip() or "-", **extra)


def log_error():
    with open(app.DATA / "errors.log", "a", encoding="utf-8") as log:
        log.write(f"\n{app.now()} agent\n{traceback.format_exc()}")


def handle(agent, token, chat, update):
    query, message = update.get("callback_query"), update.get("message")
    source = (query or {}).get("message") or message or {}
    if source.get("chat", {}).get("id") != chat or source["chat"].get("type") != "private":
        return  # strangers get no answer
    buttons = []
    try:
        if query:
            body = agent.press(query.get("data", ""))
        elif message.get("text") or message.get("caption"):
            body, buttons = agent.reply(message.get("text") or message["caption"])
        else:
            body = "I can read text messages only."
    except app.UserError as problem:
        body = str(problem)
    except Exception:
        log_error()
        body = "Something went wrong and nothing was changed."
    if query:
        try:
            call(token, "answerCallbackQuery", callback_query_id=query["id"])
        except OSError:
            pass  # only stops the small spinner on the button
    send(token, chat, body, buttons)


def run():
    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", 8796))  # a second copy would steal messages from the first
    except OSError:
        return
    config = load(CONFIG)
    if not config.get("chat"):
        raise SystemExit("Not linked yet. Run: python agent.py --connect")
    app.setup()
    state, token, chat = load(STATE), config["token"], config["chat"]
    agent, pause = Agent(state), 5
    while True:
        try:
            due = agent.reminder(datetime.now())
            if due:
                send(token, chat, due[1])
                state[due[0]] = date.today().isoformat()
                store(STATE, state)
            for update in call(token, "getUpdates", wait=45, timeout=30, offset=state.get("offset", 0),
                               allowed_updates=["message", "callback_query"]):
                state["offset"] = update["update_id"] + 1
                try:
                    handle(agent, token, chat, update)
                finally:
                    store(STATE, state)
            pause = 5
        except (OSError, ValueError, KeyError):
            time.sleep(pause)  # internet down: keep trying, more slowly
            pause = min(pause * 2, 300)
        except Exception:
            log_error()
            time.sleep(60)


def connect():
    app.setup()
    print("\nCOURT DIARY AGENT - ONE-TIME SETUP\n")
    print("In Telegram, open @BotFather, send /newbot and follow it. It gives you a token.")
    token = getpass.getpass("Paste the token here (it stays hidden) and press Enter: ").strip()
    if not re.fullmatch(r"\d+:[\w-]{30,}", token):
        raise SystemExit("That does not look like a token. Nothing was saved.")
    try:
        name = call(token, "getMe")["username"]
    except urllib.error.HTTPError:
        raise SystemExit("Telegram did not accept that token. Nothing was saved.")
    code = secrets.token_hex(8)
    print(f"\nOn your phone or this computer, open this link and press START:\n\n   https://t.me/{name}?start={code}\n")
    offset, end = 0, time.time() + 600
    while time.time() < end:
        for update in call(token, "getUpdates", wait=45, timeout=25, offset=offset):
            offset = update["update_id"] + 1
            message = update.get("message") or {}
            if message.get("text") == f"/start {code}" and message["chat"]["type"] == "private":
                store(CONFIG, {"token": token, "chat": message["chat"]["id"]})
                store(STATE, {"offset": offset})
                send(token, message["chat"]["id"], "Your court diary is linked.\n\n" + HELP)
                print("Linked. You can close this window.")
                return
    raise SystemExit("No answer in 10 minutes. Nothing was saved. Please run this again.")


if __name__ == "__main__":
    connect() if "--connect" in sys.argv else run()
