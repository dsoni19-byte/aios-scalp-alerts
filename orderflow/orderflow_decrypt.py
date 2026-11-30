"""Desktop side: pull one day's encrypted order-flow files from the public repo and decrypt them locally.

Usage:  python cloud/orderflow/orderflow_decrypt.py 2026-12-01
Needs TOKEN_ENC_KEY in the environment (the same key the cloud uses; never paste it in chat) and the gh CLI.
Output: data/orderflow/<date>/ (plain CSV/JSON).  Nothing here touches the validated warehouse.
"""

import gzip
import json
import os
import subprocess
import sys

from cryptography.fernet import Fernet

REPO = "dsoni19-byte/aios-scalp-alerts"
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def main(day):
    f = Fernet(os.environ["TOKEN_ENC_KEY"].strip().encode())
    listing = json.loads(subprocess.check_output(["gh", "api", f"repos/{REPO}/contents/data/orderflow/{day}"]))
    out = os.path.join(ROOT, "data", "orderflow", day)
    os.makedirs(out, exist_ok=True)
    for item in listing:
        name = item["name"]
        if not name.endswith(".enc"):
            continue
        blob = subprocess.check_output(["gh", "api", "-H", "Accept: application/vnd.github.raw", item["url"].split("api.github.com/")[1]])
        data = f.decrypt(blob)
        target = name[:-4]
        if target.endswith(".gz"):
            data, target = gzip.decompress(data), target[:-3]
        open(os.path.join(out, target), "wb").write(data)
        print("wrote", os.path.join(out, target), len(data), "bytes")


if __name__ == "__main__":
    main(sys.argv[1])
