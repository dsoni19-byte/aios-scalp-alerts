"""One Telegram message each evening: which cloud jobs failed since the last evening check.  Public repository: the log carries counts only.

Env: OWN_TOKEN (this run's token), KEEPER_TOKEN (read the private repo), TELEGRAM_BOT_TOKEN, CHAT_ID, DRY ("1" = send nothing), SHOW ("1" = print the message, local use only).
A repository that cannot be read is reported as NOT CHECKED, never as clean."""
import json, os, time, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

OWNER = "dsoni19-byte"
REPOS = [("aios-scalp-alerts", "OWN_TOKEN"), ("dhan-token-keeper", "KEEPER_TOKEN"), ("aios-cloud-runner", "OWN_TOKEN")]
SELF_REPO, SELF_FILE = "aios-scalp-alerts", "run-check.yml"
BAD = {"failure": "failed", "timed_out": "ran out of time", "startup_failure": "could not start", "cancelled": "stopped before finishing"}
IST = timezone(timedelta(hours=5, minutes=30))
LONGEST_JOB = timedelta(hours=12)


def get(path, token, **params):
    url = f"https://api.github.com/repos/{OWNER}/{path}?{urllib.parse.urlencode(params)}"
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "run-check"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    for wait in (5, 20, 60, None):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as r:
                return json.load(r)
        except Exception:
            if wait is None:
                raise
            time.sleep(wait)


def stamp(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def since_when(now, token):
    """Start of the window = the previous timed check, so a late timer drops nothing.  First time: 24 hours.  Never more than 7 days."""
    try:
        runs = get(f"{SELF_REPO}/actions/workflows/{SELF_FILE}/runs", token, status="success", event="schedule", per_page=1)["workflow_runs"]
        start = stamp(runs[0]["created_at"]) if runs else now - timedelta(hours=24)
    except Exception:
        start = now - timedelta(hours=24)
    return max(start, now - timedelta(days=7))


def runs_of(repo, token, start):
    page, out = 1, []
    while True:
        batch = get(f"{repo}/actions/runs", token, created=">=" + (start - LONGEST_JOB).strftime("%Y-%m-%dT%H:%M:%SZ"), per_page=100, page=page)["workflow_runs"]
        out += batch
        if len(batch) < 100:
            return out
        page += 1


def summarise(per_repo, start, now):
    """per_repo: {repo: list of runs, or None when unreadable}."""
    bad, passed, running, unread = [], 0, 0, []
    for repo, runs in per_repo.items():
        if runs is None:
            unread.append(repo)
            continue
        for r in runs:
            if r["name"] == "run-check":
                continue
            if r["status"] != "completed":
                running += 1
            elif stamp(r["updated_at"]) <= start:
                continue
            elif r["conclusion"] in BAD:
                bad.append((stamp(r["created_at"]), r["name"], BAD[r["conclusion"]]))
            elif r["conclusion"] == "success":
                passed += 1
    when = lambda t: t.astimezone(IST).strftime("%d %b %H:%M")
    lines = []
    if unread:
        lines.append("⚠️ Cloud jobs: the check is INCOMPLETE")
        lines.append("Could not read: " + ", ".join(unread))
    if bad:
        lines.append(f"❌ Cloud jobs: {len(bad)} run(s) did not finish properly")
        lines += [f"• {name}: {what}, {when(t)}" for t, name, what in sorted(bad)[-20:]]
        if len(bad) > 20:
            lines.append(f"(only the latest 20 are listed)")
    elif not unread:
        lines.append("✅ Cloud jobs: no failures")
    lines.append(f"Passed: {passed}. Still running: {running}.")
    lines.append(f"Covers {when(start)} to {when(now)}.")
    return "\n".join(lines), len(bad), passed, running, unread


def send(text):
    data = urllib.parse.urlencode({"chat_id": os.environ["CHAT_ID"], "text": text}).encode()
    for wait in (10, 30, 60, 120, None):
        try:
            with urllib.request.urlopen(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendMessage", data=data, timeout=30) as r:
                if r.status == 200:
                    return True
        except Exception as e:
            print("telegram attempt failed:", type(e).__name__)
        if wait is None:
            return False
        time.sleep(wait)


def main():
    now = datetime.now(timezone.utc)
    start = since_when(now, os.environ.get("OWN_TOKEN"))
    per_repo = {}
    for repo, key in REPOS:
        try:
            per_repo[repo] = runs_of(repo, os.environ.get(key), start)
        except Exception as e:
            print("one repository could not be read:", type(e).__name__, getattr(e, "code", ""))
            per_repo[repo] = None
    text, bad, passed, running, unread = summarise(per_repo, start, now)
    print(f"failed {bad}; passed {passed}; running {running}; unreadable repositories {len(unread)}")
    if os.environ.get("SHOW") == "1":
        print(text)
    if os.environ.get("DRY") == "1":
        return
    if not send(text):
        raise SystemExit("Telegram did not accept the message")
    print("telegram accepted")


if __name__ == "__main__":
    main()
