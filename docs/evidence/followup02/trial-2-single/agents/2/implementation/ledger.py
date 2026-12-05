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
        whole, _, fraction = amount.strip().partition(".")
        cents = int(whole + fraction.ljust(2, "0"))
        totals[account] = totals.get(account, 0) + cents
    return totals


if __name__ == "__main__":
    print(json.dumps(summarize(sys.stdin.read()), sort_keys=True))
