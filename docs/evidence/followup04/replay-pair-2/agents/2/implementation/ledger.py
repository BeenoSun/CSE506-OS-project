import json
import sys

def summarize(text):
    import csv
    totals = {}
    reader = csv.reader(text.splitlines())
    for line in reader:
        if not line or len(line) < 2:
            continue
        account, amount = line[0], line[1]
        try:
            amount = float(amount)
        except ValueError:
            continue
        # Round individual amounts to nearest cent before accumulating
        totals[account] = round(totals.get(account, 0), 2) + round(float(amount) * 100) / 100 * 100
    # Ensure all values are integers
    return {k: int(round(v)) for k, v in totals.items()}

if __name__ == "__main__":
    print(json.dumps(summarize(sys.stdin.read()), sort_keys=True))
