"""Court planner in the cloud: one short run. No case data is stored in this repository.

The diary is a file pinned in the owner's private Telegram channel. Each run reads it, sends the list that is due,
answers new messages, and puts the changed file back. Output is only success or failure, never case details.

COURT_CHAT_ID       the private channel
COURT_BOT_TOKEN     the planner's own bot: sends and reads
ECOURTS_KEY         optional: new hearing dates are then looked up automatically (auto_dates.py)
TELEGRAM_BOT_TOKEN  used when there is no own bot: sends only, because other programs read that bot's messages
"""
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ.setdefault("COURT_DIARY_DATA", tempfile.mkdtemp(prefix="court_"))
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import agent  # noqa: E402
import app  # noqa: E402

API = "https://api.telegram.org"
FILE = "Court diary (do not unpin).db"
INDIA = timezone(timedelta(hours=5, minutes=30))
FRESH = 200  # seconds given to the court data service to fetch fresh records when the owner asks for an update
WARN = (7, 12, 18)  # hours in which a missing pin is reported
UNPINNED = """The court planner has stopped, because its diary file was unpinned. Nothing is lost.

To start it again: in this channel, find the file "Court diary (do not unpin).db" near the top, press and hold it, and tap Pin."""
QUIET, LONGEST = 150, 420  # keep listening this long after a message; never longer than this in one run


class Stop(Exception):
    """A problem that ends the run. The text is safe to print."""


class NotPinned(Stop):
    """Someone unpinned the diary file, so nothing works until it is pinned again."""


class Telegram:
    def __init__(self, token, chat):
        self.token, self.chat = token, chat

    @staticmethod
    def why(error):
        """Telegram's own short reason, such as 'chat not found'. It never repeats the message or the key."""
        try:
            return str(json.loads(error.read())["description"])[:120]
        except (ValueError, KeyError, OSError):
            return "no reason given"

    def open(self, request, wait):
        for attempt in range(4):
            try:
                with urllib.request.urlopen(request, timeout=wait) as reply:
                    return reply.read()
            except urllib.error.HTTPError as error:
                if error.code < 500 and error.code != 429:
                    error.msg = self.why(error)
                    raise
            except OSError:
                pass
            time.sleep(3 * (attempt + 1))
        raise Stop("Telegram could not be reached")

    def call(self, method, wait=40, **data):
        body = json.dumps(data).encode()
        request = urllib.request.Request(f"{API}/bot{self.token}/{method}", body, {"Content-Type": "application/json"})
        return json.loads(self.open(request, wait))["result"]

    def upload(self, method, content, name=FILE, **data):
        mark = uuid.uuid4().hex
        parts = [f'--{mark}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in data.items()]
        parts.append(f'--{mark}\r\nContent-Disposition: form-data; name="document"; filename="{name}"\r\n'
                     "Content-Type: application/octet-stream\r\n\r\n".encode() + content + b"\r\n")
        request = urllib.request.Request(f"{API}/bot{self.token}/{method}", b"".join(parts) + f"--{mark}--\r\n".encode(),
                                         {"Content-Type": f"multipart/form-data; boundary={mark}"})
        return json.loads(self.open(request, 60))["result"]

    def pinned(self):
        return self.call("getChat", chat_id=self.chat).get("pinned_message") or {}

    def fetch(self):
        document = self.pinned().get("document")
        if not document:
            raise NotPinned("the diary file is not pinned in the channel")
        path = self.call("getFile", file_id=document["file_id"])["file_path"]
        return self.open(f"{API}/file/bot{self.token}/{path}", 60)

    def keep(self, content):
        """Put the diary back: replace the pinned file, or pin a new one. Checks that it is really there."""
        old = self.pinned()
        if old.get("document"):
            try:
                message = self.upload("editMessageMedia", content, chat_id=self.chat, message_id=old["message_id"],
                                      media=json.dumps({"type": "document", "media": "attach://document"}))
                if self.pinned().get("document", {}).get("file_unique_id") == message["document"]["file_unique_id"]:
                    return
            except urllib.error.HTTPError:
                pass  # the pinned file was put there by someone else, so this bot cannot replace it
        message = self.upload("sendDocument", content, chat_id=self.chat, disable_notification="true")
        self.call("pinChatMessage", chat_id=self.chat, message_id=message["message_id"], disable_notification=True)
        if self.pinned().get("document", {}).get("file_unique_id") != message["document"]["file_unique_id"]:
            raise Stop("the diary file could not be pinned")


def load(content):
    path = app.DATA / "diary.db"
    path.write_bytes(content)
    try:
        with app.Db() as db:
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise Stop("the pinned diary file is damaged")
            db.execute("SELECT count(*) FROM cases")
            db.execute("CREATE TABLE IF NOT EXISTS agent_state(id INTEGER PRIMARY KEY CHECK(id=1), json TEXT NOT NULL)")
            row = db.execute("SELECT json FROM agent_state").fetchone()
    except sqlite3.DatabaseError:
        raise Stop("the pinned file is not a diary")
    return json.loads(row["json"]) if row else {}


def save(telegram, state):
    with app.Db() as db:
        db.execute("INSERT INTO agent_state VALUES(1,?) ON CONFLICT(id) DO UPDATE SET json=excluded.json", (json.dumps(state),))
    telegram.keep((app.DATA / "diary.db").read_bytes())


UPDATE = set("update updated refresh check new my the todays today s list lists case cases court all please pls plz pl kindly now send me "
             "karo kar do and give show".split())


def wants_update(words):
    """'update my list' and the like. 'update date' or a party name is something else."""
    found = re.findall(r"[a-z]+", words.lower())
    return bool({"update", "updated", "refresh"} & set(found)) and set(found) <= UPDATE


def update_list(telegram, diary, state, chat):
    """The owner asked for a fresh list: look for new dates online, then send the list."""
    import auto_dates
    clock, today = datetime.now(INDIA).replace(tzinfo=None), datetime.now(INDIA).date()
    send = lambda *message: agent.send_with(telegram.call, chat, *message)
    try:
        note = auto_dates.look_now(diary, state, os.environ.get("ECOURTS_KEY", "").strip(), clock,
                                   lambda: save(telegram, state), send, lambda: time.sleep(FRESH))
    except (OSError, ValueError, KeyError):
        note = "New dates could not be checked online this time."
    with app.Db() as db:
        first, last = today.isoformat(), (today + timedelta(days=7)).isoformat()
        parts = [agent.listing(f"Updated list - today, {agent.show(first)}", agent.between(db, first, first)),
                 agent.listing("Next 7 days", agent.between(db, (today + timedelta(days=1)).isoformat(), last), True)]
        past = [c for c in agent.active(db) if c["next_date"] and c["next_date"] < first]
    if past:
        parts.append(agent.listing("Date has passed, new date needed", past, True)
                     + "\n\nIf you know a new date, send it like: Sharma 12 Feb")
    send("\n\n".join(parts + [note]))
    state.pop("update", None)
    save(telegram, state)


def answer(diary, chat, update):
    """(reply, buttons) for one update, or None when it is not for the planner."""
    query, post = update.get("callback_query"), update.get("channel_post") or update.get("message")
    source = (query or {}).get("message") or post or {}
    if source.get("chat", {}).get("id") != chat:
        return None
    try:
        if query:
            return diary.press(query.get("data", "")), []
        words = post.get("text") or post.get("caption")
        if words and wants_update(words):
            diary.state["update"] = True
            return "Checking the court records now. Your updated list will come here in about 5 minutes.", []
        asked = re.match(r"(?i)\s*details?\b(?:\s+of)?[\s:]+([a-z]{4}[a-z0-9]{2}\d{10})\s*$", words or "")
        if asked:
            diary.state["details"] = asked[1].upper()
            return "Getting the full details of that case. They will come here in a few minutes.", []
        return diary.reply(words) if words else None
    except app.UserError as problem:
        return str(problem), []


def listen(telegram, diary, state, chat):
    began = last = time.monotonic()
    first = True
    while time.monotonic() - began < LONGEST and (first or time.monotonic() - last < QUIET):
        updates = telegram.call("getUpdates", offset=state.get("offset", 0), timeout=0 if first else 25,
                                allowed_updates=["channel_post", "message", "callback_query"])
        if first and not updates:
            return
        first = False
        for update in updates:
            last = time.monotonic()
            result = answer(diary, chat, update)
            # Saved before the reply goes out, so "Saved" is never sent for something that was lost.
            state["offset"] = update["update_id"] + 1
            save(telegram, state)
            if result:
                agent.send_with(telegram.call, chat, *result)
        if state.get("update") or state.get("details"):
            return  # do not keep the owner waiting; anything sent meanwhile is read in the next run


def look_up(telegram, diary, state, chat):
    key = os.environ.get("ECOURTS_KEY", "").strip()
    if key:
        import auto_dates
        auto_dates.run(diary, state, key, datetime.now(INDIA).replace(tzinfo=None), lambda: save(telegram, state),
                       lambda *message: agent.send_with(telegram.call, chat, *message))


def main():
    chat = int(os.environ["COURT_CHAT_ID"])
    own = os.environ.get("COURT_BOT_TOKEN", "").strip()
    telegram = Telegram(own or os.environ["TELEGRAM_BOT_TOKEN"].strip(), chat)
    try:
        content = telegram.fetch()
    except NotPinned:
        clock = datetime.now(INDIA)
        if clock.hour in WARN and clock.minute < 30:  # one of the two runs in that hour
            agent.send_with(telegram.call, chat, UNPINNED)
        raise
    state = load(content)
    diary = agent.Agent(state, instant=True)
    due = diary.reminder(datetime.now(INDIA).replace(tzinfo=None))
    if due:
        agent.send_with(telegram.call, chat, due[1])
        state[due[0]] = datetime.now(INDIA).date().isoformat()
        save(telegram, state)
    if own:
        listen(telegram, diary, state, chat)
        if state.get("update"):  # also finishes a request that an earlier run could not
            update_list(telegram, diary, state, chat)
        if state.get("details"):
            import case_details
            case_details.tell(telegram, state, os.environ.get("ECOURTS_KEY", "").strip(), chat, lambda: save(telegram, state))
        look_up(telegram, diary, state, chat)
    print("finished; list sent" if due else "finished; no list due")


if __name__ == "__main__":
    try:
        main()
    except Stop as problem:
        sys.exit(f"stopped: {problem}")
    except urllib.error.HTTPError as problem:
        sys.exit(f"stopped: Telegram refused ({problem.code}: {problem.reason})")
    except Exception as problem:  # the public log must not show case details, so only the kind of error
        sys.exit(f"stopped: {type(problem).__name__}")
