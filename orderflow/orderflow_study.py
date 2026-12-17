"""BANKNIFTY buy/sell-split study, run where the key lives. Pre-registered rules: research/orderflow_banknifty_study/SPEC.md
(copied in the docstrings below; never tuned). Reads the ENCRYPTED recorder files in memory, writes NOTHING to disk and NOTHING
result-like to the public log: the summary goes only to the owner's private Telegram chat. Never places orders.
Local test mode:  STUDY_LOCAL=1 python orderflow/orderflow_study.py   (reads decrypted data/orderflow/<day>/ files)
"""
import glob, gzip, io, os, sys
import numpy as np
import pandas as pd
import requests

SYM, COST = "BANKNIFTY-Dec2026-FUT", 2.0
LOCAL = os.environ.get("STUDY_LOCAL") == "1"
EXPECTED = pd.date_range("2026-01-01 09:15", "2026-01-01 15:29", freq="min").strftime("%H:%M")


def load_days():
    """-> {day: DataFrame of SYM minutes} ; days with any file problem are returned in `problems`."""
    out, problems = {}, []
    days = sorted(os.path.basename(p) for p in glob.glob("data/orderflow/2026-*"))
    if LOCAL:
        for d in days:
            fs = glob.glob(f"data/orderflow/{d}/part*_orderflow_1min.csv")
            if fs:
                out[d] = pd.concat([pd.read_csv(f) for f in fs])
            else:
                problems.append((d, "no file"))
        return out, problems
    from cryptography.fernet import Fernet
    f = Fernet(os.environ["TOKEN_ENC_KEY"].strip().encode())
    for d in days:
        parts = []
        for p in (1, 2):
            fn = f"data/orderflow/{d}/part{p}_orderflow_1min.csv.gz.enc"
            if os.path.exists(fn):
                parts.append(pd.read_csv(io.BytesIO(gzip.decompress(f.decrypt(open(fn, "rb").read())))))
        if parts:
            out[d] = pd.concat(parts)
        else:
            problems.append((d, "no file"))
    return out, problems


def study():
    raw, skipped = load_days()
    rows, used = [], []
    for d, df in raw.items():
        df = df[df.symbol == SYM].drop_duplicates("minute_ist").sort_values("minute_ist")
        df = df[(df.minute_ist >= "09:15") & (df.minute_ist <= "15:29")].reset_index(drop=True)
        miss = set(EXPECTED) - set(df.minute_ist)
        if miss:
            skipped.append((d, f"{len(miss)} minutes missing"))
            continue
        used.append(d)
        df["d5"], df["v5"] = df.delta.rolling(5).sum(), df.total_vol.rolling(5).sum()
        med, i, n = df.v5.median(), 15, len(df)
        while i < n - 17:
            r = df.d5[i] / df.v5[i] if df.v5[i] > 0 else 0
            if "09:30" <= df.minute_ist[i] <= "14:45" and df.v5[i] > med and abs(r) >= 0.30:
                sgn = 1 if r > 0 else -1
                e, x = df.open[i + 1], df.open[i + 16]
                mae = (df.low[i + 1:i + 16].min() - e) if sgn > 0 else (e - df.high[i + 1:i + 16].max())
                rows.append(dict(day=d, sgn=sgn, pnl=sgn * (x - e) - COST, mae=mae, e=e, x=x))
                i += 16
            else:
                i += 1
    return pd.DataFrame(rows), used, skipped


def message(t, used, skipped):
    head = f"BANKNIFTY buy/sell study | days used {len(used)} | trades {len(t)} | days excluded {len(skipped)}: " + \
           "; ".join(f"{d[-5:]} {why}" for d, why in skipped[:8])
    if len(t) == 0:
        return head + "\nNo trades."
    ctl = [(np.random.default_rng(s).choice([-1, 1], len(t)) * (t.x - t.e) - COST).mean() for s in range(1000)]
    c95 = np.percentile(ctl, 95)
    worst, p90, big = t.pnl.min(), np.percentile(t.pnl, 10), (t.pnl < -30).mean() * 100
    testable = len(t) >= 30 and len(used) >= 20
    passed = testable and worst >= -80 and p90 >= -35 and t.pnl.mean() > 0 and t.pnl.mean() > c95
    verdict = "PASS" if passed else ("FAIL" if testable else "NOT TESTABLE (needs >=30 trades and >=20 days)")
    return (head + f"\nLOSS FIRST: worst {worst:.1f} pts, P90 loss {p90:.1f}, trades losing >30 pts {big:.0f}%, worst in-trade dip {t.mae.min():.1f}"
            f"\nAfter costs: mean {t.pnl.mean():.2f} pts, wins {(t.pnl > 0).mean()*100:.0f}%, random-direction 95th pct {c95:.2f}"
            f"\nVERDICT (rules fixed in advance): {verdict}")


def send(text):
    bot, chat = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(), os.environ.get("ORDERFLOW_CHAT_ID", "").strip()
    if not bot or not chat:
        print("RESULT (not sent, no telegram secrets):\n" + text if LOCAL else "telegram secrets missing")
        return False
    try:
        r = requests.post(f"https://api.telegram.org/bot{bot}/sendMessage", timeout=20, data={"chat_id": chat, "text": text})
        ok = r.ok and r.json().get("ok")
        print("telegram accepted" if ok else f"telegram FAILED HTTP {r.status_code}")
        return bool(ok)
    except Exception as e:  # noqa: BLE001 - never print the URL, it carries the bot token
        print(f"telegram FAILED {type(e).__name__}")
        return False


if __name__ == "__main__":
    t, used, skipped = study()
    print(f"days used {len(used)}, excluded {len(skipped)}, trades {len(t)}")  # counts only; results go to Telegram, not the public log
    sys.exit(0 if send(message(t, used, skipped)) or LOCAL else 1)
