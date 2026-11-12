import csv
import io
import json
import sys

def summarize(text):
    totals = {}
    for row in csv.reader(io.StringIO(text)):
        if not row:
            continue
        account, amount = row
        sign = -1 if amount.startswith("-") else 1
        whole, _, fraction = amount.lstrip("+-").partition(".")
        cents = sign * (int(whole or "0") * 100 + int(fraction.ljust(2, "0")))
        totals[account] = totals.get(account, 0) + cents
    return totals

if __name__ == "__main__":
    print(json.dumps(summarize(sys.stdin.read()), sort_keys=True))
