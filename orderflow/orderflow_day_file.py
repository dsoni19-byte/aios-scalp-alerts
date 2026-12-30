"""After the close: send the whole day, minute by minute with from-9:15 totals, as a PDF to the private Order Flow channel,
so it can be opened on the phone at any time (owner 2026-12-17).

Reads the ENCRYPTED recorder files of the day in memory; the PDF is built in memory, sent to Telegram and never written
into the public repository. Public log shows counts and status only.
Env: TOKEN_ENC_KEY  TELEGRAM_BOT_TOKEN  ORDERFLOW_CHAT_ID  DAY=yyyy-mm-dd (empty = today, IST) ; LOCAL=1 reads plain
data/orderflow/<day>/ ; DRY=1 sends nothing.  Buy/sell = recorder approximation, not exchange data."""
import csv
import datetime as dt
import gzip
import io
import json
import os
import sys
import types
from zoneinfo import ZoneInfo

import requests

sys.modules.setdefault("websocket", types.ModuleType("websocket"))  # the recorder needs it, this short job does not install it
from orderflow_recorder import current_month  # noqa: E402

SESSION = ((9, 15), (15, 44))  # same minutes the recorder's day check expects
ROWS_PER_PAGE = 56


def read(day, part, name):
    """Text of one saved file, or None when that part has not been saved."""
    local = os.environ.get("LOCAL") == "1"
    path = f"data/orderflow/{day}/part{part}_{name}" + ("" if local else (".gz.enc" if name.endswith(".csv") else ".enc"))
    if not os.path.exists(path):
        return None
    if local:
        return open(path, encoding="utf-8").read()
    from cryptography.fernet import Fernet
    data = Fernet(os.environ["TOKEN_ENC_KEY"].strip().encode()).decrypt(open(path, "rb").read())
    return (gzip.decompress(data) if name.endswith(".csv") else data).decode()


def day_minutes(day):
    """{underlying: {minute: (buy, sell)}} for the near month, plus feed gaps. Morning rows before 12:15, afternoon from it."""
    rows, gaps = [], []
    texts = {p: read(day, p, "orderflow_1min.csv") for p in (1, 2)}
    for part, text in texts.items():
        if text is None:
            continue
        both = all(texts.values())
        for r in csv.DictReader(io.StringIO(text)):
            if not both or (r["minute_ist"] < "12:15") == (part == 1):
                rows.append(r)
        meta = read(day, part, "gaps.json")
        gaps += json.loads(meta).get("gaps", []) if meta else []
    out = {}
    for und in ("BANKNIFTY", "NIFTY"):
        sym = current_month({r["symbol"] for r in rows}, und)  # same month as the Order Flow and Delta messages
        out[und] = {r["minute_ist"]: (int(float(r["buy_vol"])), int(float(r["sell_vol"]))) for r in rows if r["symbol"] == sym}
    return out, gaps


def side(d):
    return "B" if d > 0 else "S" if d < 0 else "="


def table_lines(mins):
    """One line per minute: that minute's BUY/SELL/DIFF, then the totals from 09:15. A missing minute is stated, and every
    total after it carries *."""
    (sh, sm), (eh, em) = SESSION
    out, buy, sell, gap = [], 0, 0, False
    for k in range(sh * 60 + sm, eh * 60 + em + 1):
        m = f"{k // 60:02d}:{k % 60:02d}"
        if m in mins:
            b, s = mins[m]
            buy, sell = buy + b, sell + s
            one = f"{b:>8}{s:>8}{b - s:>+9} {side(b - s)}"
        else:
            gap, one = True, f"{'DATA MISSING':<27}"
        out.append(f"{m:<6}{one} |{buy:>9}{sell:>9}{buy - sell:>+10} {side(buy - sell)}{' *' if gap else ''}")
    return out, gap


def pages(day, data, gaps):
    head = ["", f"{'':<6}{'THIS MINUTE':^27} |{'TOTAL FROM 9:15':^30}",
            f"{'TIME':<6}{'BUY':>8}{'SELL':>8}{'DIFF':>9}   |{'BUY':>9}{'SELL':>9}{'DIFF':>10}"]
    out = []
    for und, mins in data.items():
        lines, gap = table_lines(mins)
        for i in range(0, len(lines), ROWS_PER_PAGE):
            title = [f"ORDER FLOW {day} - {und}  (B = more buying, S = more selling)"]
            foot = ["", "Buy/sell is an estimate from the live feed, not exchange data."]
            if gap:
                foot.append("* = a minute is missing, so this total is incomplete.")
            if gaps:
                foot.append("Feed dropped: " + ", ".join(f"{g[0][11:16]}-{g[1][11:16]}" for g in gaps[:6]))
            out.append(title + head + lines[i:i + ROWS_PER_PAGE] + foot)
    return out


def pdf(page_lines):
    """A plain A4 PDF in Courier, written by hand so nothing extra has to be installed."""
    n = len(page_lines)
    objs = ["<< /Type /Catalog /Pages 2 0 R >>",
            f"<< /Type /Pages /Count {n} /Kids [{' '.join(f'{4 + 2 * i} 0 R' for i in range(n))}] >>",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>"]
    for i, lines in enumerate(page_lines):
        body = "BT /F1 10 Tf 12 TL 36 806 Td\n" + "".join(
            "(%s) '\n" % t.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for t in lines) + "ET"
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> /Contents {5 + 2 * i} 0 R >>")
        objs.append(f"<< /Length {len(body)} >>\nstream\n{body}\nendstream")
    out, offsets = "%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n" + "".join(f"{p:010d} 00000 n \n" for p in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    return out.encode("latin-1")


def main():
    day = os.environ.get("DAY", "").strip() or dt.datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")
    data, gaps = day_minutes(day)
    counts = {u: len(m) for u, m in data.items()}
    if not any(counts.values()):
        print(day, "no recording: nothing sent")
        return 1
    doc = pdf(pages(day, data, gaps))
    print(day, "minutes", counts, "pdf bytes", len(doc))
    if os.environ.get("DRY") == "1":
        if os.environ.get("OUT"):
            open(os.environ["OUT"], "wb").write(doc)
        return 0
    try:
        r = requests.post(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendDocument", timeout=60,
                          data={"chat_id": os.environ["ORDERFLOW_CHAT_ID"], "caption": f"Order Flow full day {day}"},
                          files={"document": (f"OrderFlow_{day}.pdf", doc, "application/pdf")})
        ok = bool(r.ok and r.json().get("ok"))
        print("telegram", r.status_code, ok)
    except Exception as e:  # noqa: BLE001 - never print the URL, it carries the bot token
        ok = False
        print("telegram failed:", type(e).__name__)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
