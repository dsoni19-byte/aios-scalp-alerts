"""Daily request budget for Dhan's data APIs (owner 'Yes, do it', 2026-12-09; Dhan reply #6793495: 5 a second and 100,000 a day).

Every request the store sends passes Dhan.wait_slot(), which calls take() first, so one counter sees all of them: the fill, the second ask and the
contract copy, retries included (a refused request still counts against the day).  The count of the IST day is kept in release option-requests as
requests_<day>.json, saved every SAVE_EVERY requests and when a run ends, so the hourly runs share it.  The store stops at LIMIT; the contract copy may go on
to HARD, so today's contracts can still be taken.  Both stay under Dhan's 100,000 so other jobs on the same account keep room.

Limits of this design (not hidden): other jobs on the same Dhan account are NOT counted; Dhan does not say when its day starts, the IST calendar day is
assumed; a run that is killed loses at most SAVE_EVERY requests of the count (inside the margin).  An unreadable count raises: it never reads as zero."""
import json
import os
import threading
import time

TAG = "option-requests"
LIMIT, HARD, SAVE_EVERY = 90_000, 95_000, 500


class Spent(Exception):
    """The day's request budget is used up."""


def _gh(*args):
    from option_store import gh
    return gh(*args)


def _now():
    from option_store import now
    return now()


def _log(msg):
    from option_store import log
    log(msg)


class Budget:
    def __init__(self):
        self.lock = threading.Lock()
        self.day, self.used, self.saved, self.alerted = None, 0, 0, False

    def _read(self, day):
        """-> (used, alerted) for the day; (0, False) only when GitHub says the release or file is not there."""
        for attempt in range(1, 4):
            r = _gh("release", "download", TAG, "-p", f"requests_{day}.json", "-O", "-")
            if not r.returncode:
                j = json.loads(r.stdout.decode())
                if j.get("day") != day:
                    raise RuntimeError("request count file is for another day")
                return int(j["used"]), bool(j.get("alerted"))
            err = r.stderr.decode(errors="replace")
            if "release not found" in err or "no assets match" in err:
                return 0, False
            time.sleep(5 * attempt)
        raise RuntimeError("cannot read today's request count")

    def _write(self):
        """Best effort: a failed save is logged and tried again at the next save point."""
        os.makedirs("work", exist_ok=True)
        path = os.path.join("work", f"requests_{self.day}.json")
        with open(path, "w") as f:
            json.dump({"day": self.day, "used": self.used, "alerted": self.alerted}, f)
        r = None
        for attempt in range(1, 4):
            r = _gh("release", "upload", TAG, path, "--clobber")
            if not r.returncode:
                break
            if "release not found" in r.stderr.decode(errors="replace"):
                _gh("release", "create", TAG, "--title", TAG, "--notes", "Dhan request count per day (D43). Not data.", "--latest=false")
            time.sleep(5 * attempt)
        os.remove(path)
        if r.returncode:
            _log(f"request count not saved ({self.used}): {r.stderr.decode(errors='replace')[-120:]}")
        else:
            self.saved = self.used

    def _switch(self, day):
        if self.day is not None and self.used != self.saved:
            self._write()
        self.used, self.alerted = self._read(day)
        self.day, self.saved = day, self.used
        _log(f"Dhan requests counted so far on {day}: {self.used} (store stops at {LIMIT})")

    def take(self, limit=LIMIT):
        """Count one request about to be sent; raises Spent when the day's budget is used up."""
        with self.lock:
            day = _now().date().isoformat()
            if day != self.day:
                self._switch(day)
            if self.used >= limit:
                raise Spent(f"{self.used} requests used on {day}, limit {limit}")
            self.used += 1
            if self.used - self.saved >= SAVE_EVERY:
                self._write()

    def first_alert(self):
        """True once per day: the caller sends the one 'budget used up' message."""
        with self.lock:
            if self.alerted:
                return False
            self.alerted = True
            self._write()
            return True

    def flush(self):
        with self.lock:
            if self.day is not None and self.used != self.saved:
                self._write()


budget = Budget()
