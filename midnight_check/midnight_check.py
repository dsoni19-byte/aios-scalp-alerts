"""One-off cloud check, night of 8-9 December 2026.  PUBLIC repository: this program must never print data, keys or file
contents -- only counts, file names by index, and its own plain message.  All other program output is captured and dropped.

It reads the private data copy, runs the normal update (which asks the providers again for the early 7 December
captures now that they are old enough) and the normal completeness check, then says how many of the 1,128 are checked.
Nothing is written back anywhere.  --rehearse moves the clock forward and sends nothing.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DAY = "2026-12-07"
TARGET = {(i, d): n for i in ("BANKNIFTY", "NIFTY", "SENSEX") for d, n in (("index_candles", 375), ("option_chain_snapshot", 1))}
TOTAL = sum(TARGET.values())      # 1,128
LIST = ("import json; from src import data_completeness as D; from src.config_loader import load_config; "
        "r = D.assess(load_config('config')); print('FINDINGS=' + json.dumps({'end': r['scope'].get('end'), "
        "'findings': [{k: str(f.get(k, '')) for k in ('instrument', 'dataset', 'date', 'detail', 'flags')} for f in r['findings']]}))")


def why(finding: dict, options_login: bool) -> str:
    text = (finding.get("detail", "") + " " + finding.get("flags", "")).lower()
    if "frozen" in text:
        return "it is inside a saved research version, which is never changed automatically"
    if finding["dataset"] == "option_chain_snapshot" and not options_login:
        return "this cloud has no OI Pulse login, so a final copy cannot be fetched"
    if "settle" in text or "provisional" in text or "before the provider" in text:
        return "a final copy could not be fetched, so only the early copy is there"
    return "it did not pass the data check"


def message(result: dict | None, problems: list, options_login: bool = True) -> tuple:
    """Pure: (text, records checked).  No result means nothing is confirmed."""
    head = "Check of 7 December records (done in the cloud, PC not needed)"
    if not result or not result.get("end") or result["end"] < DAY:
        return f"⚠ {head}\n\nThe check could not run, so none of the {TOTAL:,} can be called checked.\n" + "\n".join(f"• {p}" for p in problems[:4]), 0
    open_ = {(f["instrument"], f["dataset"]): f for f in result["findings"] if f["date"] == DAY and (f["instrument"], f["dataset"]) in TARGET}
    left = sum(TARGET[k] for k in open_)
    lines = [head, "", f"• Now checked: {TOTAL - left:,} of {TOTAL:,}", f"• Still not checked: {left:,}"]
    for (inst, ds), f in sorted(open_.items()):
        lines.append(f"   {inst} {'prices' if ds == 'index_candles' else 'options file'}: {why(f, options_login)}")
    other = [f for f in result["findings"] if (f["date"], f["instrument"], f["dataset"]) not in {(DAY, *k) for k in TARGET}]
    if other:
        days = sorted({f["date"] for f in other})
        lines.append(f"• Separately, {len(other)} other file(s) ({days[0]} to {days[-1]}) are not checked yet.")
    lines += [f"• {p}" for p in problems[:3]]
    lines += ["", "Checked on a cloud copy. Your PC updates its own records when it next runs."]
    return "\n".join(lines), TOTAL - left


def quiet(cmd: list, cwd: Path, timeout: int) -> subprocess.CompletedProcess:
    """Run a program step with ALL its output captured: nothing from the private data reaches the public log."""
    return subprocess.run([sys.executable, "-X", "utf8", *cmd], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)


def dhan_login(keeper: Path) -> tuple:
    from cryptography.fernet import Fernet
    tok = Fernet(os.environ["TOKEN_ENC_KEY"].strip().encode()).decrypt((keeper / "state" / "token.enc").read_bytes()).decode().strip()
    print(f"::add-mask::{tok}")
    part = tok.split(".")[1]
    cid = str(json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))).get("dhanClientId") or "")
    print(f"::add-mask::{cid}")
    return tok, cid


def telegram(method: str, payload: dict) -> bool:
    import requests
    try:
        r = requests.post(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN'].strip()}/{method}", json=payload, timeout=30)
        return bool(r.json().get("ok"))
    except Exception as e:  # noqa: BLE001 -- type only: the error text holds the bot token
        print("telegram:", type(e).__name__)
        return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True, help="holds proj/ (the unpacked data copy)")
    ap.add_argument("--keeper", required=True, help="checkout of the private repository (read only)")
    ap.add_argument("--rehearse", action="store_true")
    ap.add_argument("--already", type=int, default=-1, help="records reported checked by an earlier message")
    a = ap.parse_args()
    work, keeper = Path(a.work).resolve(), Path(a.keeper).resolve()
    proj = work / "proj"
    if a.rehearse:
        os.environ["PYTHONPATH"] = str(HERE / "rehearsal_clock")
        os.environ.setdefault("CLOCK_AHEAD_HOURS", "14")
    oipulse = os.environ.get("OIPULSE_TOKEN", "").strip()
    problems: list = []
    result = None
    cred = work / "oi_pulse_oh_bot" / "config" / "data_sources.yaml"
    try:
        tok, cid = dhan_login(keeper)
        cred.parent.mkdir(parents=True, exist_ok=True)
        cred.write_text(json.dumps({"dhan": {"client_id": cid, "access_token": tok}, "oipulse": {"token": oipulse}}), encoding="utf-8")
        names = [x for n in ("BANKNIFTY", "NIFTY", "SENSEX") for x in ("--underlying", n)]
        for label, cmd, limit in (("Bringing in the cloud files", ["-m", "src.cloud_ingest", "--from-dir", str(keeper / "collect")], 900),
                                  ("The data update", ["-m", "src.daily_update", *names, "--lookback-days", "14", "--pull-chain"], 1500)):
            try:
                r = quiet(cmd, proj, limit)
                print(f"{label}: exit {r.returncode}")
                # without an OI Pulse login the update is expected to report option errors; the message says why per file
                if r.returncode != 0 and (oipulse or label != "The data update"):
                    problems.append(f"{label} reported a problem")
            except subprocess.TimeoutExpired:
                problems.append(f"{label} took too long and was stopped")
        out = quiet(["-c", LIST], proj, 900)
        line = next((x for x in out.stdout.splitlines() if x.startswith("FINDINGS=")), None)
        if line:
            result = json.loads(line[len("FINDINGS="):])
        else:
            problems.append("The completeness check reported a problem")
            last = (out.stderr.strip().splitlines() or ["?"])[-1]
            print("completeness check failed:", last.split(":")[0][:60])
    except Exception as e:  # noqa: BLE001 -- the owner must always get a message; type only, the log is public
        problems.append(f"The check stopped ({type(e).__name__})")
    finally:
        if cred.exists():
            cred.unlink()
    text, checked = message(result, problems, bool(oipulse))
    print(text)
    channel = os.environ.get("SCALPING_CHAT_ID", "").strip()
    if a.rehearse:
        reachable = telegram("getChat", {"chat_id": channel})      # reads the channel's name only; posts nothing
        print(f"REHEARSAL: nothing sent; channel reachable={reachable}; checked={checked}; problems={len(problems)}; options login={bool(oipulse)}")
        return 0 if result and reachable and checked else 1
    if checked <= a.already:
        print("no change since the last message; nothing sent")
        return 0
    if not telegram("sendMessage", {"chat_id": channel, "text": text[:3900]}):
        print("NOT SENT")
        return 1
    (work / "midnight-sent.txt").write_text(str(checked), encoding="utf-8")
    print("sent")
    return 0


if __name__ == "__main__":
    sys.exit(main())
