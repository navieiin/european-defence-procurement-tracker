"""
TED collector v3

Collects defence-related TED notices in monthly windows with JSON
checkpoints, reconciles each month against the API total, and falls back
to daily windows for months that do not match.

Usage examples:
    python ted_collector.py --start 2026-01-01
    python ted_collector.py --start 2025-01-01 --end 2025-12-31
    python ted_collector.py --start 2018-01-01 --end 2018-12-31

Windows that end within the last --refresh-days days are re-collected on
every run (late publications and corrections). Older finished windows are
skipped. Delete a checkpoint file to force one window to be collected again.
"""

import argparse
import calendar
import csv
import json
import os
import time
from datetime import date, timedelta

import requests

URL = "https://api.ted.europa.eu/v3/notices/search"
CHECKPOINT_DIR = "checkpoints_v3"
SEARCH_TERM = "FT=defence"

BATCH_LIMIT = 250
MAX_RETRIES = 8
PAUSE_SECONDS = 2

# Fields confirmed by the probe. Lot-level and winner fields only have data
# for newer (eForms) notices; older notices simply return nothing for them.
FIELDS = [
    "publication-number",
    "publication-date",
    "notice-title",
    "buyer-name",
    "buyer-country",
    "buyer-legal-type",
    "classification-cpv",
    "notice-type",
    "form-type",
    "contract-nature",
    "procedure-type",
    "legal-basis",
    "place-of-performance",
    "total-value",
    "total-value-cur",
    "estimated-value-proc",
    "estimated-value-cur-proc",
    "estimated-value-lot",
    "estimated-value-cur-lot",
    "result-value-lot",
    "result-value-cur-lot",
    "winner-name",
    "winner-selection-status",
    "deadline-receipt-tender-date-lot",
]

os.makedirs(CHECKPOINT_DIR, exist_ok=True)


# --------------------------------------------------
# API call with retry (respects Retry-After)
# --------------------------------------------------

def post_with_retry(payload):
    for attempt in range(MAX_RETRIES):
        response = requests.post(URL, json=payload, timeout=60)

        if response.status_code == 429:
            retry_after = response.headers.get("Retry-After")
            if retry_after and retry_after.isdigit():
                wait_time = int(retry_after)
            else:
                wait_time = min(10 * (2 ** attempt), 300)
            print(f"  Rate limit reached. Waiting {wait_time} seconds...")
            time.sleep(wait_time)
            continue

        response.raise_for_status()
        return response.json()

    raise RuntimeError("Maximum retries exceeded.")


# --------------------------------------------------
# Checkpoint helpers
# --------------------------------------------------

def checkpoint_path(label):
    return os.path.join(CHECKPOINT_DIR, f"{label}.json")


def new_state(label, start, end):
    return {
        "label": label,
        "start": start.strftime("%Y%m%d"),
        "end": end.strftime("%Y%m%d"),
        "total": None,
        "token": None,
        "complete": False,
        "notices": {},
    }


def load_state(label, start, end):
    path = checkpoint_path(label)
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return new_state(label, start, end)


def save_state(state):
    path = checkpoint_path(state["label"])
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(tmp_path, path)


# --------------------------------------------------
# Collect one window (resumable)
# --------------------------------------------------

def collect_window(label, start, end, force=False):
    state = load_state(label, start, end)

    window_changed = state["end"] != end.strftime("%Y%m%d")

    if state["complete"]:
        if force or window_changed:
            print(f"[{label}] refreshing finished window.")
            state = new_state(label, start, end)
        else:
            print(f"[{label}] already complete "
                  f"({len(state['notices'])} notices), skipping.")
            return state
    elif state["token"]:
        print(f"[{label}] resuming with {len(state['notices'])} notices.")

    query = (
        f"{SEARCH_TERM} AND "
        f"publication-date >= {state['start']} AND "
        f"publication-date <= {state['end']}"
    )

    batch_number = 0

    while True:
        payload = {
            "query": query,
            "fields": FIELDS,
            "limit": BATCH_LIMIT,
            "scope": "ALL",
            "paginationMode": "ITERATION",
        }
        if state["token"]:
            payload["iterationNextToken"] = state["token"]

        try:
            data = post_with_retry(payload)
        except requests.HTTPError as error:
            status = error.response.status_code if error.response is not None else None
            if state["token"] and status in (400, 404, 410):
                print(f"[{label}] saved token rejected ({status}); "
                      "restarting this window.")
                state = new_state(label, start, end)
                save_state(state)
                continue
            raise

        if data.get("timedOut"):
            raise RuntimeError(f"TED API timed out in window {label}.")

        if state["total"] is None:
            state["total"] = data.get("totalNoticeCount", 0)

        batch = data.get("notices", [])
        batch_number += 1

        for notice in batch:
            state["notices"][notice.get("publication-number")] = notice

        state["token"] = data.get("iterationNextToken")

        if not batch or not state["token"]:
            state["complete"] = True

        save_state(state)

        print(f"[{label}] batch {batch_number}: {len(batch)} returned, "
              f"{len(state['notices'])}/{state['total']} collected.")

        if state["complete"]:
            break

        time.sleep(PAUSE_SECONDS)

    time.sleep(PAUSE_SECONDS)
    return state


# --------------------------------------------------
# Windows
# --------------------------------------------------

def month_windows(start, end):
    windows = []
    year, month = start.year, start.month
    while date(year, month, 1) <= end:
        first = max(date(year, month, 1), start)
        last = min(date(year, month, calendar.monthrange(year, month)[1]), end)
        windows.append((f"{year}-{month:02d}", first, last))
        month += 1
        if month == 13:
            month, year = 1, year + 1
    return windows


def day_windows(start, end):
    day = start
    while day <= end:
        yield day.strftime("%Y-%m-%d"), day, day
        day += timedelta(days=1)


# --------------------------------------------------
# Main
# --------------------------------------------------

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", default="2026-01-01")
    parser.add_argument("--end", default=date.today().isoformat())
    parser.add_argument("--refresh-days", type=int, default=45,
                        help="re-collect windows ending within this many "
                             "days of today (0 disables)")
    args = parser.parse_args()

    start = date.fromisoformat(args.start)
    end = date.fromisoformat(args.end)
    today = date.today()

    reconciliation = []

    for label, w_start, w_end in month_windows(start, end):

        force = args.refresh_days > 0 and \
            w_end >= today - timedelta(days=args.refresh_days)

        month_state = collect_window(label, w_start, w_end, force=force)
        collected = dict(month_state["notices"])
        api_total = month_state["total"]
        method = "month"

        if len(collected) != api_total:
            print(f"[{label}] MISMATCH: API {api_total}, "
                  f"collected {len(collected)}. Retrying by day...")
            daily_total = 0
            for d_label, d_start, d_end in day_windows(w_start, w_end):
                d_state = collect_window(d_label, d_start, d_end, force=force)
                daily_total += d_state["total"] or 0
                collected.update(d_state["notices"])
            method = f"month+day (daily API total {daily_total})"

        reconciliation.append({
            "window": label,
            "api_total": api_total,
            "collected": len(collected),
            "difference": (api_total or 0) - len(collected),
            "method": method,
            "status": "OK" if len(collected) == api_total else "CHECK",
        })

    print("\n" + "=" * 60)
    print("RECONCILIATION")
    print("=" * 60)
    for row in reconciliation:
        print(f"{row['window']}: API {row['api_total']}, "
              f"collected {row['collected']}, diff {row['difference']}, "
              f"{row['status']} ({row['method']})")

    out_name = f"reconciliation_{start}_{end}.csv"
    with open(out_name, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=reconciliation[0].keys())
        writer.writeheader()
        writer.writerows(reconciliation)
    print(f"\nSaved {out_name}")
    print("Next step: python build_database.py")


if __name__ == "__main__":
    main()