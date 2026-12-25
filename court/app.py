"""My Court Diary: a private case diary that runs only on this computer. No case limit.

Start:  pythonw app.py            (opens the window)
Data:   data/diary.db, data/documents, data/backups
"""
import csv
import io
import json
import mimetypes
import os
import re
import socket
import sqlite3
import subprocess
import sys
import threading
import traceback
import urllib.parse
import urllib.request
import webbrowser
import zipfile
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import parsers

HERE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("COURT_DIARY_DATA") or HERE / "data")
PORTS = range(int(os.environ.get("COURT_DIARY_PORT") or 8791), int(os.environ.get("COURT_DIARY_PORT") or 8791) + 5)
APP_ID = "my-court-diary"
MAX_BODY = 200 * 1024 * 1024
KEEP_BACKUPS = 60
LOCK = threading.RLock()

DEFAULT_FOLDERS = ["Civil Cases", "Criminal Cases", "Bails", "High Court", "DRT", "MSME", "My Cases"]
SCHEMA = """
CREATE TABLE IF NOT EXISTS folders(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE);
CREATE TABLE IF NOT EXISTS cases(
  id INTEGER PRIMARY KEY, folder_id INTEGER NOT NULL REFERENCES folders(id),
  court_type TEXT DEFAULT '', court_name TEXT DEFAULT '', court_room TEXT DEFAULT '', judge TEXT DEFAULT '',
  case_type TEXT DEFAULT '', case_no TEXT DEFAULT '', case_year TEXT DEFAULT '', cnr TEXT DEFAULT '',
  petitioner TEXT DEFAULT '', respondent TEXT DEFAULT '', our_side TEXT DEFAULT '',
  client_name TEXT DEFAULT '', client_phone TEXT DEFAULT '', stage TEXT DEFAULT '',
  next_date TEXT DEFAULT '', filed_on TEXT DEFAULT '', status TEXT DEFAULT 'active', notes TEXT DEFAULT '',
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, deleted_at TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS hearings(
  id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL REFERENCES cases(id), date TEXT NOT NULL,
  purpose TEXT DEFAULT '', business TEXT DEFAULT '', next_date TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS day_notes(date TEXT PRIMARY KEY, text TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS documents(
  id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL REFERENCES cases(id), name TEXT NOT NULL,
  stored TEXT NOT NULL, size INTEGER NOT NULL, added_at TEXT NOT NULL);
"""
CASE_FIELDS = [f for f in parsers.FIELDS if f != "folder"]


class UserError(Exception):
    """A problem to show to the user in plain words."""


def now():
    return datetime.now().isoformat(timespec="seconds")


def connect():
    db = sqlite3.connect(DATA / "diary.db", timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
    except sqlite3.Error:
        db.close()
        raise
    return db


class Db:
    """One transaction: commits when all goes well, otherwise nothing is saved."""

    def __enter__(self):
        LOCK.acquire()
        try:
            self.db = connect()
        except BaseException:
            LOCK.release()
            raise
        return self.db

    def __exit__(self, kind, *_):
        try:
            self.db.rollback() if kind else self.db.commit()
        finally:
            self.db.close()
            LOCK.release()


def setup():
    (DATA / "documents").mkdir(parents=True, exist_ok=True)
    (DATA / "backups").mkdir(parents=True, exist_ok=True)
    with Db() as db:
        db.executescript(SCHEMA)
        if not db.execute("SELECT 1 FROM folders").fetchone():
            db.executemany("INSERT INTO folders(name) VALUES(?)", [(n,) for n in DEFAULT_FOLDERS])
    today = date.today().isoformat()
    if not list((DATA / "backups").glob(f"diary_{today}*.db")):
        backup()


def backup(tag=""):
    with LOCK:
        target = DATA / "backups" / f"diary_{datetime.now():%Y-%m-%d_%H%M%S}{tag}.db"
        src, dst = connect(), sqlite3.connect(target)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        for old in sorted((DATA / "backups").glob("diary_*.db"))[:-KEEP_BACKUPS]:
            old.unlink()
    return target.name


def restore(name):
    if name not in [p.name for p in (DATA / "backups").glob("diary_*.db")]:
        raise UserError("That backup was not found.")
    with LOCK:
        src = sqlite3.connect(DATA / "backups" / name)
        try:
            if src.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise UserError("That backup file is damaged, so nothing was changed.")
            src.execute("SELECT count(*) FROM cases")
            memory = sqlite3.connect(":memory:")
            src.backup(memory)
        finally:
            src.close()
        backup("_before-restore")
        dst = connect()
        try:
            memory.backup(dst)
        finally:
            dst.close()
            memory.close()


def text(value, limit=20000):
    return str(value if value is not None else "").strip()[:limit]


def iso(value, label="Date", required=False):
    value = text(value)
    if not value:
        if required:
            raise UserError(f"{label} is needed.")
        return ""
    parsed = parsers.parse_date(value)
    if not parsed:
        raise UserError(f"{label} is not a valid date: {value}")
    return parsed


def folder_id(db, name):
    name = text(name, 80) or "My Cases"
    row = db.execute("SELECT id FROM folders WHERE name=?", (name,)).fetchone()
    return row["id"] if row else db.execute("INSERT INTO folders(name) VALUES(?)", (name,)).lastrowid


def case_row(db, case_id):
    row = db.execute("SELECT * FROM cases WHERE id=?", (case_id,)).fetchone()
    if not row:
        raise UserError("That case was not found.")
    return row


def clean_case(data):
    row = {f: text(data.get(f)) for f in CASE_FIELDS if f in data}
    for field, label in (("next_date", "Next date"), ("filed_on", "Filing date")):
        if field in row:
            row[field] = iso(row[field], label)
    if "status" in row:
        row["status"] = "disposed" if re.match(r"(?i)dispos|decid|closed", row["status"]) else "active"
    if "cnr" in row:
        row["cnr"] = re.sub(r"[^A-Za-z0-9]", "", row["cnr"]).upper()
    return row


def find_duplicate(db, row, ignore=0):
    """Same CNR, or same type + number + year when the courts do not clearly differ."""
    if row.get("cnr"):
        hit = db.execute("SELECT * FROM cases WHERE cnr=? AND id<>? AND deleted_at=''", (row["cnr"], ignore)).fetchone()
        if hit:
            return hit
    if not (row.get("case_no") and row.get("case_year")):
        return None
    for hit in db.execute("SELECT * FROM cases WHERE upper(case_type)=? AND case_no=? AND case_year=? AND id<>? AND deleted_at=''",
                          (row.get("case_type", "").upper(), row["case_no"], row["case_year"], ignore)):
        differs = any(row.get(f) and hit[f] and row[f].lower() != hit[f].lower()
                      for f in ("cnr", "court_type", "court_name", "petitioner"))
        if not differs:
            return hit
    return None


def insert_case(db, row, folder):
    row = {**{"status": "active"}, **row, "folder_id": folder, "created_at": now(), "updated_at": now()}
    cols = ",".join(row)
    return db.execute(f"INSERT INTO cases({cols}) VALUES({','.join('?' * len(row))})", list(row.values())).lastrowid


def update_case(db, case_id, row):
    row = {**row, "updated_at": now()}
    db.execute(f"UPDATE cases SET {','.join(k + '=?' for k in row)} WHERE id=?", [*row.values(), case_id])


def save_case(db, data):
    row = clean_case(data)
    if not (row.get("petitioner") or row.get("respondent") or row.get("case_no") or row.get("cnr")):
        raise UserError("Please enter a party name, a case number or a CNR number.")
    case_id = int(data.get("id") or 0)
    if not data.get("allow_duplicate"):
        hit = find_duplicate(db, row, case_id)
        if hit:
            raise UserError(f"This case is already in the diary: {label(hit)}")
    folder = folder_id(db, data.get("folder"))
    if case_id:
        case_row(db, case_id)
        update_case(db, case_id, {**row, "folder_id": folder})
    else:
        case_id = insert_case(db, row, folder)
    return {"id": case_id}


def label(row):
    number = "-".join(x for x in (row["case_type"], row["case_no"], row["case_year"]) if x)
    parties = " v/s ".join(x for x in (row["petitioner"], row["respondent"]) if x)
    return " ".join(x for x in (number, parties) if x) or row["cnr"]


def save_hearing(db, data):
    case = case_row(db, int(data.get("case_id") or 0))
    held = iso(data.get("date"), "Hearing date", required=True)
    following = iso(data.get("next_date"), "Next date")
    disposed = bool(data.get("disposed"))
    if following and following <= held:
        raise UserError("The next date must be after the hearing date.")
    db.execute("INSERT INTO hearings(case_id,date,purpose,business,next_date) VALUES(?,?,?,?,?)",
               (case["id"], held, text(data.get("purpose")), text(data.get("business")), following))
    row = {"next_date": "" if disposed else following}
    if text(data.get("stage")):
        row["stage"] = text(data.get("stage"))
    if disposed:
        row["status"] = "disposed"
    # An old hearing typed in later must not wipe out a newer date already fixed.
    if disposed or following or not case["next_date"] or case["next_date"] <= held:
        if not (following and case["next_date"] > following and not disposed):
            update_case(db, case["id"], row)


def add_history(db, case_id, history):
    have = {r["date"] for r in db.execute("SELECT date FROM hearings WHERE case_id=?", (case_id,))}
    for item in history or []:
        day = parsers.parse_date(item.get("date"))
        if day and day not in have:
            have.add(day)
            db.execute("INSERT INTO hearings(case_id,date,purpose,next_date) VALUES(?,?,?,?)",
                       (case_id, day, text(item.get("purpose")), parsers.parse_date(item.get("next_date"))))


def import_rows(db, data):
    """Add new cases. For cases already here, fill blanks and move the next date forward if asked."""
    added, updated, skipped = 0, 0, []
    for number, raw in enumerate(data.get("rows") or [], 1):
        try:
            row = clean_case(raw)
        except UserError as problem:
            skipped.append(f"Row {number}: {problem}")
            continue
        if not (row.get("petitioner") or row.get("respondent") or row.get("case_no") or row.get("cnr")):
            skipped.append(f"Row {number}: no party name, case number or CNR")
            continue
        target = int(raw.get("update_id") or 0)
        hit = case_row(db, target) if target else find_duplicate(db, row)
        if hit:
            change = {k: v for k, v in row.items() if v and not hit[k]}
            if row.get("next_date", "") > hit["next_date"]:
                old = hit["next_date"]
                if old and old <= date.today().isoformat():
                    add_history(db, hit["id"], [{"date": old, "purpose": hit["stage"], "next_date": row["next_date"]}])
                change["next_date"] = row["next_date"]
                for field in ("stage", "court_room", "judge"):
                    if row.get(field):
                        change[field] = row[field]
            if row.get("status") == "disposed" and hit["status"] != "disposed":
                change["status"], change["next_date"] = "disposed", ""
            if change:
                update_case(db, hit["id"], change)
            add_history(db, hit["id"], raw.get("history"))
            updated += bool(change)
            if not change:
                skipped.append(f"Row {number}: already in the diary ({label(hit)})")
        else:
            case_id = insert_case(db, row, folder_id(db, raw.get("folder") or data.get("folder")))
            add_history(db, case_id, raw.get("history"))
            added += 1
    return {"added": added, "updated": updated, "skipped": skipped}


def save_folder(db, data):
    name = text(data.get("name"), 80)
    if not name:
        raise UserError("Please type a folder name.")
    try:
        if data.get("id"):
            db.execute("UPDATE folders SET name=? WHERE id=?", (name, int(data["id"])))
        else:
            db.execute("INSERT INTO folders(name) VALUES(?)", (name,))
    except sqlite3.IntegrityError:
        raise UserError(f"A folder named {name} already exists.")


def delete_folder(db, data):
    if db.execute("SELECT 1 FROM cases WHERE folder_id=?", (int(data["id"]),)).fetchone():
        raise UserError("This folder still has cases (or deleted cases in the bin). Move them first.")
    db.execute("DELETE FROM folders WHERE id=?", (int(data["id"]),))


def save_day_note(db, data):
    day = iso(data.get("date"), required=True)
    note = text(data.get("text"))
    if note:
        db.execute("INSERT INTO day_notes VALUES(?,?) ON CONFLICT(date) DO UPDATE SET text=excluded.text", (day, note))
    else:
        db.execute("DELETE FROM day_notes WHERE date=?", (day,))


def delete_document(db, data):
    row = db.execute("SELECT * FROM documents WHERE id=?", (int(data["id"]),)).fetchone()
    if row:
        # Taken off the case, but the file itself is kept in documents/_removed.
        bin_dir = DATA / "documents" / "_removed"
        bin_dir.mkdir(exist_ok=True)
        path = DATA / "documents" / row["stored"]
        if path.exists():
            path.replace(bin_dir / row["stored"])
        db.execute("DELETE FROM documents WHERE id=?", (row["id"],))


def mark(value):
    def run(db, data):
        case_row(db, int(data["id"]))
        update_case(db, int(data["id"]), {"deleted_at": now() if value else ""})
    return run


ACTIONS = {
    "case": save_case, "case/delete": mark(True), "case/restore": mark(False),
    "hearing": save_hearing,
    "hearing/delete": lambda db, d: db.execute("DELETE FROM hearings WHERE id=?", (int(d["id"]),)) and None,
    "folder": save_folder, "folder/delete": delete_folder, "daynote": save_day_note,
    "import": import_rows, "document/delete": delete_document,
}


def state():
    with Db() as db:
        grab = lambda sql: [dict(r) for r in db.execute(sql)]
        return {
            "folders": grab("SELECT * FROM folders ORDER BY name"),
            "cases": grab("SELECT * FROM cases"),
            "hearings": grab("SELECT * FROM hearings ORDER BY date DESC, id DESC"),
            "day_notes": {r["date"]: r["text"] for r in db.execute("SELECT * FROM day_notes")},
            "documents": grab("SELECT id,case_id,name,size,added_at FROM documents ORDER BY id DESC"),
            "backups": sorted((p.name for p in (DATA / "backups").glob("diary_*.db")), reverse=True),
            "data_folder": str(DATA),
        }


def export_csv():
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([f.replace("_", " ").title() for f in parsers.FIELDS])
    with Db() as db:
        for r in db.execute("SELECT c.*, f.name folder FROM cases c JOIN folders f ON f.id=c.folder_id "
                            "WHERE deleted_at='' ORDER BY f.name, next_date"):
            # A leading = or @ would run as a formula in Excel.
            writer.writerow(["'" + r[f] if r[f][:1] in ("=", "@") else r[f] for f in parsers.FIELDS])
    return ("\ufeff" + out.getvalue()).encode("utf-8")


def export_ics():
    esc = lambda s: re.sub(r"([\\;,])", r"\\\1", s).replace("\n", "\\n")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//My Court Diary//EN"]
    with Db() as db:
        for r in db.execute("SELECT * FROM cases WHERE deleted_at='' AND status='active' AND next_date>=? ORDER BY next_date",
                            (date.today().isoformat(),)):
            end = date.fromisoformat(r["next_date"]) + timedelta(days=1)
            place = ", ".join(x for x in (r["court_type"], r["court_name"], r["court_room"] and "Room " + r["court_room"]) if x)
            lines += ["BEGIN:VEVENT", f"UID:case-{r['id']}@{APP_ID}", f"DTSTAMP:{datetime.now():%Y%m%dT%H%M%S}",
                      f"DTSTART;VALUE=DATE:{r['next_date'].replace('-', '')}", f"DTEND;VALUE=DATE:{end:%Y%m%d}",
                      "SUMMARY:" + esc("Court: " + label(r)), "LOCATION:" + esc(place), "DESCRIPTION:" + esc(r["stage"]),
                      "BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:Court date tomorrow", "TRIGGER:-PT6H", "END:VALARM", "END:VEVENT"]
    lines.append("END:VCALENDAR")
    folded = []
    for line in lines:  # calendar files allow at most 75 bytes on a line
        part = ""
        for ch in line:
            if len((part + ch).encode()) > 73:
                folded.append(part)
                part = " "
            part += ch
        folded.append(part)
    return ("\r\n".join(folded) + "\r\n").encode("utf-8")


def export_zip():
    name = backup()
    out = io.BytesIO()
    with LOCK, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(DATA / "backups" / name, "diary.db")
        for path in (DATA / "documents").glob("*"):
            if path.is_file():
                z.write(path, "documents/" + path.name)
    return out.getvalue()


INLINE = {"application/pdf", "image/png", "image/jpeg", "image/gif", "image/webp", "text/plain"}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass  # pythonw has no console to write to

    def send(self, body, kind="application/json", status=200, filename=None, inline=False):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", kind + ("; charset=utf-8" if kind.startswith("text/") or kind.endswith("json") else ""))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'")
        if filename:
            how = "inline" if inline else "attachment"
            self.send_header("Content-Disposition", f"{how}; filename*=UTF-8''{urllib.parse.quote(filename)}")
        self.end_headers()
        self.wfile.write(body)

    def allowed(self):
        """Only this computer's own window may talk to the diary; other websites may not."""
        port = self.server.server_address[1]
        if self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}"):
            return True
        self.close_connection = True
        self.send({"error": "Not allowed"}, status=403)
        return False

    def guard(self, work):
        try:
            work()
        except UserError as problem:
            self.send({"error": str(problem)}, status=400)
        except (ConnectionError, TimeoutError):
            pass
        except Exception:
            with open(DATA / "errors.log", "a", encoding="utf-8") as log:
                log.write(f"\n{now()} {self.path}\n{traceback.format_exc()}")
            self.close_connection = True
            self.send({"error": "Something went wrong and nothing was saved. Details are in data/errors.log."}, status=500)

    def do_GET(self):
        if self.allowed():
            self.guard(self.get)

    def get(self):
        path = urllib.parse.urlparse(self.path).path
        stamp = date.today().isoformat()
        static = {"/": "index.html", "/app.js": "app.js", "/style.css": "style.css", "/icon.svg": "icon.svg"}
        if path in static:
            file = HERE / "static" / static[path]
            kind = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml"}[file.suffix]
            self.send(file.read_bytes(), kind)
        elif path == "/api/ping":
            self.send({"app": APP_ID, "data": str(DATA)})
        elif path == "/api/state":
            self.send(state())
        elif path == "/api/export.csv":
            self.send(export_csv(), "text/csv", filename=f"court-cases-{stamp}.csv")
        elif path == "/api/calendar.ics":
            self.send(export_ics(), "text/calendar", filename=f"court-dates-{stamp}.ics")
        elif path == "/api/backup.zip":
            self.send(export_zip(), "application/zip", filename=f"court-diary-backup-{stamp}.zip")
        elif re.fullmatch(r"/doc/\d+", path):
            with Db() as db:
                row = db.execute("SELECT * FROM documents WHERE id=?", (int(path[5:]),)).fetchone()
            file = DATA / "documents" / row["stored"] if row else None
            if not file or not file.exists():
                raise UserError("That document file is missing.")
            kind = mimetypes.guess_type(row["name"])[0] or "application/octet-stream"
            safe = kind in INLINE
            self.send(file.read_bytes(), kind if safe else "application/octet-stream", filename=row["name"], inline=safe)
        else:
            self.send({"error": "Not found"}, status=404)

    def do_POST(self):
        if not self.allowed():
            return
        size = int(self.headers.get("Content-Length") or 0)
        if self.headers.get("X-Court-Diary") != "1" or size > MAX_BODY:
            self.close_connection = True
            self.send({"error": "File too large (limit 200 MB)." if size > MAX_BODY else "Not allowed"}, status=403)
            return
        body = self.rfile.read(size)
        self.guard(lambda: self.post(body))

    def post(self, body):
        url = urllib.parse.urlparse(self.path)
        action = url.path.removeprefix("/api/")
        if action == "document":
            query = dict(urllib.parse.parse_qsl(url.query))
            name = Path(query.get("name", "").replace("\\", "/")).name or "document"
            with Db() as db:
                case = case_row(db, int(query.get("case") or 0))
                stored = f"{case['id']}_{datetime.now():%Y%m%d%H%M%S%f}{Path(name).suffix[:10]}"
                (DATA / "documents" / stored).write_bytes(body)
                db.execute("INSERT INTO documents(case_id,name,stored,size,added_at) VALUES(?,?,?,?,?)",
                           (case["id"], name, stored, len(body), now()))
            return self.send({"ok": True})
        data = json.loads(body or b"{}")
        if action == "parse":
            kind, rows = parsers.parse_any(data.get("text"))
            with Db() as db:
                for row in rows:
                    hit = find_duplicate(db, {**row, "cnr": text(row.get("cnr"))})
                    row["existing"] = label(hit) if hit else ""
            return self.send({"kind": kind, "rows": rows})
        if action == "backup":
            return self.send({"name": backup()})
        if action == "restore":
            restore(text(data.get("name")))
            return self.send({"ok": True})
        if action not in ACTIONS:
            return self.send({"error": "Not found"}, status=404)
        with Db() as db:
            result = ACTIONS[action](db, data)
        self.send({"ok": True, **(result if isinstance(result, dict) else {})})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False  # on Windows, reuse would let two copies share one port


def running_port():
    for port in PORTS:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=1) as reply:
                answer = json.load(reply)
                if answer.get("app") == APP_ID and answer.get("data") == str(DATA):
                    return port
        except (OSError, ValueError, AttributeError):
            continue
    return None


def open_window(port):
    url = f"http://127.0.0.1:{port}/"
    for browser in (r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
                    r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
                    r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"):
        browser = os.path.expandvars(browser)
        if os.path.exists(browser):
            subprocess.Popen([browser, f"--app={url}"])
            return
    webbrowser.open(url)


def main():
    show = "--no-window" not in sys.argv
    port = running_port()
    if port:
        if show:
            open_window(port)
        return
    setup()
    for port in PORTS:
        try:
            server = Server(("127.0.0.1", port), Handler)
            break
        except (OSError, socket.error):
            continue
    else:
        raise SystemExit("No free port for My Court Diary")
    if show:
        threading.Timer(0.3, open_window, [port]).start()
    server.serve_forever()


if __name__ == "__main__":
    main()
