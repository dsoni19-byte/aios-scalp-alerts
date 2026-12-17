"""One-off: post the first-2-minute (09:15+09:16) total BUY / SELL quantity per day to the private Order Flow channel.
Reads the ENCRYPTED recorder tables in memory (TOKEN_ENC_KEY), writes nothing to disk, public log shows counts only.
Env: DAYS=2026-12-08,2026-12-09  TOKEN_ENC_KEY  TELEGRAM_BOT_TOKEN  ORDERFLOW_CHAT_ID ; LOCAL=1 reads plain data/orderflow/<day>/ ; DRY=1 prints, sends nothing.
Buy/sell = recorder approximation (quote + tick rule on feed snapshots), not exchange data."""
import csv, gzip, io, os, sys
import pandas as pd
import requests
from orderflow_recorder import flow_text, merge_tables

MINUTES = ("09:15", "09:16")
LOCAL, DRY = os.environ.get("LOCAL") == "1", os.environ.get("DRY") == "1"


def load(day):
    """Morning table, with the afternoon part merged in when it exists."""
    def read(part):
        fn = f"data/orderflow/{day}/part{part}_orderflow_1min.csv" + ("" if LOCAL else ".gz.enc")
        if not os.path.exists(fn):
            return None
        if LOCAL:
            return open(fn, encoding="utf-8").read()
        from cryptography.fernet import Fernet
        f = Fernet(os.environ["TOKEN_ENC_KEY"].strip().encode())
        return gzip.decompress(f.decrypt(open(fn, "rb").read())).decode()

    morning, afternoon = (read(1), read(2))
    if morning is None:
        return None
    table = list(csv.reader(io.StringIO(morning)))
    if afternoon is not None:
        table = merge_tables(table, list(csv.reader(io.StringIO(afternoon))))
    return pd.DataFrame(table[1:], columns=table[0])


def message(day, df):
    """Same layout as the daily messages: RANGE=09:15-09:25 gives those minutes, empty = 09:15 and 09:16."""
    first, last = (os.environ.get("RANGE", "").strip() or "09:15-09:16").split("-")
    mins = [f"{k // 60:02d}:{k % 60:02d}" for k in range(int(first[:2]) * 60 + int(first[3:]), int(last[:2]) * 60 + int(last[3:]) + 1)]
    cols = ["symbol", "minute_ist", "open", "high", "low", "close", "buy_vol", "sell_vol", "unclassified_vol", "delta", "total_vol"]
    rows = [[r[0], r[1], r[2], r[3], r[4], r[5], int(r[6]), int(r[7]), int(r[8]), int(r[9]), int(r[10])]
            for r in df[cols].drop_duplicates(["symbol", "minute_ist"]).itertuples(index=False)]
    return flow_text(day, [cols] + rows, mins, asked=True)


def main():
    ok = 0
    for day in os.environ["DAYS"].split(","):
        df = load(day.strip())
        if df is None:
            print(day, "no file")
            continue
        msg = message(day.strip(), df)
        if DRY:
            print(msg)
            continue
        r = requests.post(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendMessage",
                          json={"chat_id": os.environ["ORDERFLOW_CHAT_ID"], "text": msg, "parse_mode": "HTML"}, timeout=20)
        print(day, "telegram", r.status_code, r.json().get("ok"))
        ok += bool(r.ok)
    return 0 if DRY or ok else 1


sys.exit(main())
