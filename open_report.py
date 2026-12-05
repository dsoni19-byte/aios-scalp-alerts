"""Runs in the cloud when the open-fetch download ends: join the encrypted parts, compute buy 09:15 -> sell up to 09:30 by gap size and direction,
send a plain summary to Telegram.  Public repository: the log carries counts only; inputs and replies stay encrypted.
Same price and cost rules as the PC script open930.py."""
import gzip, json, os, subprocess, tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from cryptography.fernet import Fernet

IST = timezone(timedelta(hours=5, minutes=30))
BANDS = (">=0.35%", "0.20-0.35%", "<0.20%")
NAMES = {BANDS[0]: "0.35% or more", BANDS[1]: "0.20-0.35%", BANDS[2]: "below 0.20%"}
EARLIER_RUN = "47492702701"          # first, cancelled run: one part with usable data
M = lambda s: int(s[:2]) * 60 + int(s[3:])


def price_at(bars, m):
    if m in bars:
        return bars[m][0]
    for k in range(m - 1, m - 6, -1):
        if k in bars:
            return bars[k][3]
    return None


def compute(replies, gaps):
    """replies: iterable of dicts as written by open_fetch.py; gaps: [[inst, period, day, gap, atm], ...]"""
    books = {}
    for r in replies:
        x = r["rows"]
        if not x:
            continue
        for t, o, h, l, c, k in zip(x["timestamp"], x["open"], x["high"], x["low"], x["close"], x["strike"]):
            tm = datetime.fromtimestamp(t, IST)
            books.setdefault((r["index"], r["date"], r["type"]), {}).setdefault(int(round(k)), {})[tm.hour * 60 + tm.minute] = (o, h, l, c)
    cells, planned, covered = {}, {}, {}
    exits = [f"09:{m:02d}" for m in range(16, 31)]
    for inst, period, day, g, atm in gaps:
        side, sgn, typ = ("up", 1, "CALL") if g > 0 else ("down", -1, "PUT")
        band = BANDS[0] if abs(g) >= 0.0035 else BANDS[1] if abs(g) >= 0.0020 else BANDS[2]
        planned[inst] = planned.get(inst, 0) + 1
        bars = books.get((inst, day, typ), {}).get(atm + sgn * (100 if inst == "NIFTY" else 200), {})
        e = bars.get(M("09:15"))
        if e is None:
            continue
        covered[inst] = covered.get(inst, 0) + 1
        for ex in exits:
            x = price_at(bars, M(ex))
            if x is None:
                continue
            cost = 4.0 + 40.0 / 30.0 + 0.0015 * x
            cells.setdefault((inst, period, band, side, ex), []).append((day[:4], x - e[0] - cost, x - (e[1] + e[2]) / 2 - cost))
    return cells, planned, covered


def messages(cells, planned, covered):
    out = []
    mean = lambda a: sum(a) / len(a)
    for inst, period in dict.fromkeys((k[0], k[1]) for k in sorted(cells, reverse=True)):
        lines = [f"9:30 test - part 2: {inst}, {period}",
                 f"Buy at 9:15 in the gap direction (up = call, down = put), strike {100 if inst == 'NIFTY' else 200} points out. Points after costs: first price / average price.",
                 f"Days with prices: {covered.get(inst, 0)} of {planned.get(inst, 0)}."]
        for band in BANDS:
            for side in ("down", "up"):
                n = len(cells.get((inst, period, band, side, "09:17"), []))
                lines.append(f"\nGap {side} {NAMES[band]} ({n} days)")
                for ex in ("09:17", "09:20", "09:25", "09:30"):
                    z = cells.get((inst, period, band, side, ex))
                    if z:
                        lines.append(f"sell {ex[1:]}: {mean([r[1] for r in z]):+.0f} / {mean([r[2] for r in z]):+.0f}")
        keys = [k for k in cells if k[:2] == (inst, period)]
        every = [k for k in keys if all(mean([r[2] for r in cells[k] if r[0] == y]) > 0 for y in {r[0] for r in cells[k]})]
        lines.append(f"\nSell times 9:16-9:30 x 6 gap groups: {len(keys)} checked, {len(every)} made money at the average price in every year.")
        lines.append("NOT PROVEN: many combinations tried, and the 9:15 price may not be obtainable.")
        out.append("\n".join(lines))
    return out


def main():
    box = Fernet(os.environ["TOKEN_ENC_KEY"].strip().encode())
    gaps = json.loads(box.decrypt(Path("open_gaps.enc").read_bytes()))
    replies, seen = [], set()
    for run in (os.environ["RUN_ID"], EARLIER_RUN):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["gh", "run", "download", run, "-R", os.environ["GITHUB_REPOSITORY"], "-D", tmp])
            parts = sorted(Path(tmp).rglob("open.enc"))
            print("run", run, "parts", len(parts), flush=True)
            for f in parts:
                for line in gzip.decompress(box.decrypt(f.read_bytes())).decode().splitlines():
                    r = json.loads(line)
                    key = (r["index"], r["date"], r["type"], r["offset"])
                    if r["rows"] and key not in seen:
                        seen.add(key)
                        replies.append(r)
    cells, planned, covered = compute(replies, gaps)
    print("replies", len(replies), "days planned", sum(planned.values()), "days with prices", sum(covered.values()), flush=True)
    texts = messages(cells, planned, covered) or ["9:30 test: the cloud download ended without usable data. No results."]
    if os.environ.get("DRY") == "1":
        print("dry run:", len(texts), "messages built, nothing sent")
        return
    for text in texts:
        r = requests.post(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendMessage", timeout=30,
                          data={"chat_id": os.environ["CHAT_ID"], "text": text[:4000]})
        print("telegram accepted:", r.status_code == 200)
        if r.status_code != 200:
            raise SystemExit("Telegram did not accept the message")


if __name__ == "__main__":
    main()
