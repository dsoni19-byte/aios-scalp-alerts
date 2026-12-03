"""Cloud finisher: join the fetched parts, top up what is missing (inside the approved request cap), run the locked analysis and send a plain summary to
Telegram.  Public repository: the log carries counts only; data, rules and results are stored only encrypted.
Env: TOKEN_ENC_KEY, RUN_ID, DRY (1 = no top-up, no figures), GITHUB_TOKEN_RO, KEEPER_PAT, TELEGRAM_BOT_TOKEN, CHAT_ID."""
import gzip, io, json, os, shutil, subprocess, sys, tarfile
from pathlib import Path

import requests
from cryptography.fernet import Fernet

HERE = Path.cwd()
W = HERE / "work"
SCRATCH = W / "research/data/nk_adjust_scratch"
CAP_AT_LAUNCH = 6470
LABELS = ["ATM"] + [f"ATM{o:+d}" for o in range(-10, 11) if o]
BOX = Fernet(os.environ["TOKEN_ENC_KEY"].strip().encode())
DRY = os.environ.get("DRY") == "1"


def send(text):
    r = requests.post(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendMessage", timeout=30,
                      data={"chat_id": os.environ["CHAT_ID"], "text": text})
    print("telegram accepted:", r.status_code == 200)
    if r.status_code != 200:
        raise SystemExit("Telegram did not accept the message")


def unpack(blob, calls):
    with tarfile.open(fileobj=io.BytesIO(BOX.decrypt(blob))) as t:
        for m in t.getmembers():
            if not m.isfile():
                continue
            name, data = Path(m.name).name, t.extractfile(m).read()
            if name.endswith(".json.gz") or name.endswith(".NO_DATA"):
                (SCRATCH / "raw" / name).write_bytes(data)
            elif name == "analyse.py":
                d = W / "research/scripts/nk_adjust_2026-12-03"
                d.mkdir(parents=True, exist_ok=True)
                (d / name).write_bytes(data)
            elif name == "calls.jsonl":
                calls += data.decode().splitlines()


def missing(blocks):
    out = []
    for a, b in blocks:
        if (SCRATCH / "raw" / f"{a}.NO_DATA").exists():
            continue
        out += [[a, b, k, s] for k in LABELS for s in ("CALL", "PUT") if not (SCRATCH / "raw" / f"{a}_{k}_{s}.json.gz").exists()]
    return out


def line(name, s):
    return (f"{name}: worst week {s['worst']} pts (Rs {round(s['worst'] * 65):,}), average {s['mean']}, losing weeks {s['loss_weeks']} of {s['n']}, "
            f"lost more than 1 pt in {s['loss_over_1pt']}, year total {s['total']} pts")


def main():
    (SCRATCH / "raw").mkdir(parents=True, exist_ok=True)
    calls = []
    unpack((HERE / "nk_pc.enc").read_bytes(), [])
    subprocess.run(["gh", "run", "download", os.environ["RUN_ID"], "-D", "parts"], env={**os.environ, "GH_TOKEN": os.environ["GITHUB_TOKEN_RO"]})
    parts = sorted(Path("parts").rglob("nk_part.enc"))
    for p in parts:
        unpack(p.read_bytes(), calls)
    blocks = json.loads((HERE / "nk_blocks.json").read_text())
    todo = missing(blocks)
    spare = CAP_AT_LAUNCH - len(calls)
    print(f"parts {len(parts)}; requests used by parts {len(calls)}; missing {len(todo)}; spare {spare}")
    if todo and not DRY and len(todo) <= spare:
        Path("nk_plan.json").write_text(json.dumps({"cap": spare, "items": todo}))
        shutil.rmtree("out", ignore_errors=True)
        subprocess.run([sys.executable, "nk_fetch.py"], env={**os.environ, "PART": "0", "PARTS": "1", "LIMIT": "0", "GH_TOKEN": os.environ["KEEPER_PAT"]})
        Path("state/token.enc").unlink(missing_ok=True)
        for f in Path("out/raw").glob("*"):
            shutil.copy(f, SCRATCH / "raw" / f.name)
        todo = missing(blocks)
        print("after top-up, missing", len(todo))
    total = len(blocks) * 42
    r = subprocess.run([sys.executable, str(W / "research/scripts/nk_adjust_2026-12-03/analyse.py")], capture_output=True, text=True)
    if r.returncode != 0:
        print("analysis failed:", (r.stderr.strip().splitlines() or ["?"])[-1].split(":")[0])
        raise SystemExit(1)
    res = json.loads((SCRATCH / "results.json").read_text())
    print("analysis ran")
    with tarfile.open("res.tar", "w") as t:
        t.add(SCRATCH, arcname="scratch")
    Path("nk_result.enc").write_bytes(BOX.encrypt(Path("res.tar").read_bytes()))
    if DRY:
        send("NK test: this is only a delivery check. The real result will arrive here by itself after the cloud fetch finishes (about 11 pm today). Nothing for you to do.")
        return
    if len(todo) > 0.05 * total or not res["all"]["adjusted"].get("n"):
        send(f"NK test: NOT a result. {len(todo)} of {total} data requests are missing (or no week could be priced). The saved data is kept; Claude will complete it next session.")
        raise SystemExit(1)
    a, u = res["all"]["adjusted"], res["all"]["unadjusted"]
    excluded = sum(res["excluded"].values())
    verdict = ("No week lost more than 1 point after adjusting, in this one year only. This is not yet proof." if a["worst"] >= -1
               else f"NOT no-loss: even after adjusting, the worst week lost {-a['worst']} points.")
    send("\n".join([
        "NK adjustment test, Nifty, Dec 2025 to Nov 2026 (after costs, per 1 lot)",
        verdict,
        line("With NK adjustment", a),
        line("Left alone", u),
        f"Side-weeks used {res['side_weeks_used']}, left out for missing prices {excluded}; data requests missing {len(todo)} of {total}; "
        f"trigger happened in {res['triggered_only']['adjusted'].get('n', 0)}.",
        "Strike levels were chosen by Claude, not NK. Prices come from Dhan's past-data route, which differs slightly from our own recordings. Not advice.",
    ]))


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:
        print("finish failed:", type(e).__name__)
        send("NK test: the cloud finishing step failed. The fetched data is kept for 30 days; Claude will fix it next session.")
        raise SystemExit(1)
