import csv
import io
import json
import sys


def summarize(text):
    totals = {}
    for row in csv.reader(io.StringIO(text, newline="")):
        if not row:
            continue
        account, amount = row
        amount = amount.strip()
        dollars, _, fraction = amount.lstrip("+-").partition(".")
        cents = int(dollars or "0") * 100 + int(fraction.ljust(2, "0"))
        if amount.startswith("-"):
            cents = -cents
        totals[account] = totals.get(account, 0) + cents
    return totals


if __name__ == "__main__":
    sys.stdin.reconfigure(newline="")
    print(json.dumps(summarize(sys.stdin.read()), sort_keys=True))
