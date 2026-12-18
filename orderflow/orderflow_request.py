"""After-market replies (owner 2026-12-17): a short job started by the Cloudflare service when the owner types in the
Order Flow channel outside recording hours.  Reads the saved encrypted files from the checkout and replies in the same
layout as during the market.  Env: REQUEST  TOKEN_ENC_KEY  TELEGRAM_BOT_TOKEN  ORDERFLOW_CHAT_ID ; LOCAL=1 reads plain
data/orderflow/<day>/ (test).  A request for "today" on a day without a recording means the latest recorded day."""
import datetime as dt
import glob
import os
import sys
import types

import orderflow_recorder as r


def saved(day, part, name):
    path = f"data/orderflow/{day}/part{part}_{name}"
    if os.environ.get("LOCAL") == "1":  # plain test files
        path = path[:-len(".enc")]
        path = path[:-len(".gz")] if path.endswith(".gz") else path
        if not os.path.exists(path):
            return None
        data = open(path, "rb").read()
        return r.gzip.compress(data) if name.endswith(".gz.enc") else data
    return r.fernet().decrypt(open(path, "rb").read()) if os.path.exists(path) else None


def latest_day():
    days = [os.path.basename(os.path.dirname(p)) for p in glob.glob("data/orderflow/*/part*_orderflow_1min.csv*")]
    return max(days, default=None)


def reply(text, now):
    """Reply text, or None when the message is not a request."""
    today = now.strftime("%Y-%m-%d")
    request = r.parse_request(text, today)
    if request is None:
        return None
    day, count, show = request
    if day == today and not glob.glob(f"data/orderflow/{today}/part*_orderflow_1min.csv*"):
        day = latest_day() or today  # weekend, holiday or before the open
    r.saved = saved
    end_of_day = dt.datetime.fromisoformat(day).replace(hour=23, minute=59)
    return r.request_reply(types.SimpleNamespace(day=""), (day, count, show), end_of_day, {})


def full_day_file(text, now):
    """True when the message asked for a full-day PDF (and it has been sent, or the missing recording announced)."""
    today = now.strftime("%Y-%m-%d")
    day = r.parse_file_request(text, today)
    if day is None:
        return False
    if day == today and not glob.glob(f"data/orderflow/{today}/part*_orderflow_1min.csv*"):
        day = latest_day() or today  # weekend, holiday or before the open
    if not glob.glob(f"data/orderflow/{day}/part*_orderflow_1min.csv*"):
        r.send_order_text(f"Order Flow: no recording for {day}.")
        return True
    os.environ["DAY"] = day
    import orderflow_day_file
    if orderflow_day_file.main() != 0:
        raise SystemExit(1)
    return True


def main():
    if full_day_file(os.environ.get("REQUEST", ""), r.now()):
        return 0
    text = reply(os.environ.get("REQUEST", ""), r.now())
    if text is None:
        print("not a request: nothing sent")
        return 0
    return 0 if r.send_order_text(text) else 1


if __name__ == "__main__":
    sys.exit(main())
