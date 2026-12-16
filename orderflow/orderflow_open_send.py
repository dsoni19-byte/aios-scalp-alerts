"""One-off: post the first-2-minute (09:15+09:16) total BUY / SELL quantity per day to the private Order Flow channel.
Reads the ENCRYPTED recorder tables in memory (TOKEN_ENC_KEY), writes nothing to disk, public log shows counts only.
Env: DAYS=2026-12-08,2026-12-09  TOKEN_ENC_KEY  TELEGRAM_BOT_TOKEN  ORDERFLOW_CHAT_ID ; LOCAL=1 reads plain data/orderflow/<day>/ ; DRY=1 prints, sends nothing.
Buy/sell = recorder approximation (quote + tick rule on feed snapshots), not exchange data."""
import gzip, io, os, sys
import pandas as pd
import requests

MINUTES = ("09:15", "09:16")
LOCAL, DRY = os.environ.get("LOCAL") == "1", os.environ.get("DRY") == "1"


def load(day):
    parts = []
    if LOCAL:
        fn = f"data/orderflow/{day}/part1_orderflow_1min.csv"
        return pd.read_csv(fn) if os.path.exists(fn) else None
    from cryptography.fernet import Fernet
    f = Fernet(os.environ["TOKEN_ENC_KEY"].strip().encode())
    fn = f"data/orderflow/{day}/part1_orderflow_1min.csv.gz.enc"
    if os.path.exists(fn):
        return pd.read_csv(io.BytesIO(gzip.decompress(f.decrypt(open(fn, "rb").read()))))
    return None


def message(day, df):
    out = [f"Order Flow - first 2 min (09:15-09:16) - {day}"]
    for und in ("BANKNIFTY", "NIFTY"):
        d = df[df.symbol.str.split("-").str[0].eq(und) & df.minute_ist.isin(MINUTES)]
        if d.empty:
            out.append(f"\n{und}: DATA MISSING (not 'no trading')")
            continue
        sym = d.groupby("symbol").total_vol.sum().idxmax()  # near month = most volume
        d = d[d.symbol == sym].drop_duplicates("minute_ist")
        if set(d.minute_ist) != set(MINUTES):
            out.append(f"\n{und}: DATA MISSING for {sorted(set(MINUTES) - set(d.minute_ist))} (not 'no trading')")
            continue
        out.append(f"\n{und}\nBUY  {int(d.buy_vol.sum())}\nSELL {int(d.sell_vol.sum())}")
    return "\n".join(out)


def minute_list(day, df, first, last):
    """One line per minute first..last (inclusive) with total buy/sell of the near-month future."""
    want = [f"{m // 60:02d}:{m % 60:02d}" for m in range(int(first[:2]) * 60 + int(first[3:]), int(last[:2]) * 60 + int(last[3:]) + 1)]
    out = [f"Order Flow minute by minute {first}-{last} - {day}"]
    for und in ("BANKNIFTY", "NIFTY"):
        d = df[df.symbol.str.split("-").str[0].eq(und)]
        out.append(f"\n{und}")
        if d.empty:
            out.append("DATA MISSING (not 'no trading')")
            continue
        d = d[d.symbol == d.groupby("symbol").total_vol.sum().idxmax()]
        for m in want:
            r = d[d.minute_ist == m]
            out.append(f"{m}  BUY {int(r.buy_vol.iloc[0])}  SELL {int(r.sell_vol.iloc[0])}" if len(r) else f"{m}  DATA MISSING")
    return "\n".join(out)


def main():
    ok = 0
    for day in os.environ["DAYS"].split(","):
        df = load(day.strip())
        if df is None:
            print(day, "no file")
            continue
        span = os.environ.get("RANGE", "").strip()  # e.g. 09:17-09:25 ; empty = the first-2-minute total
        msg = minute_list(day.strip(), df, *span.split("-")) if span else message(day.strip(), df)
        if DRY:
            print(msg)
            continue
        r = requests.post(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendMessage",
                          json={"chat_id": os.environ["ORDERFLOW_CHAT_ID"], "text": msg}, timeout=20)
        print(day, "telegram", r.status_code, r.json().get("ok"))
        ok += bool(r.ok)
    return 0 if DRY or ok else 1


sys.exit(main())
