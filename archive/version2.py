import calendar
import csv
import json
import os
import time
import xml.etree.ElementTree as ET
from datetime import date, timedelta

import pycountry
import requests


# --------------------------------------------------
# Configuration
# --------------------------------------------------

URL = "https://api.ted.europa.eu/v3/notices/search"
CPV_FILE = "cpv_2008_xml/cpv_2008.xml"
CHECKPOINT_DIR = "checkpoints"
OUTPUT_CSV = "procurement_notices.csv"
RECONCILIATION_CSV = "reconciliation.csv"

SEARCH_TERM = "FT=defence"
START_DATE = date(2026, 1, 1)
END_DATE = date(2026, 11, 27)

BATCH_LIMIT = 250
MAX_RETRIES = 8
PAUSE_BETWEEN_BATCHES = 2

FIELDS = [
    "publication-number",
    "notice-title",
    "buyer-name",
    "buyer-country",
    "publication-date",
    "classification-cpv",
]

os.makedirs(CHECKPOINT_DIR, exist_ok=True)


# --------------------------------------------------
# 1. CPV 2008 classifications
# --------------------------------------------------

def load_cpv(path):
    cpv = {}
    root = ET.parse(path).getroot()
    for element in root.findall(".//CPV"):
        code = element.get("CODE")
        for text_element in element.findall("TEXT"):
            if text_element.get("LANG") == "EN":
                cpv[code.split("-")[0]] = text_element.text.strip()
    return cpv


# --------------------------------------------------
# 2. API call with retry (respects Retry-After)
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
# 3. Checkpoint helpers
# --------------------------------------------------

def checkpoint_path(label):
    return os.path.join(CHECKPOINT_DIR, f"{label}.json")


def load_state(label, start, end):
    path = checkpoint_path(label)
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return new_state(label, start, end)


def new_state(label, start, end):
    return {
        "label": label,
        "start": start.strftime("%Y%m%d"),
        "end": end.strftime("%Y%m%d"),
        "total": None,
        "token": None,
        "complete": False,
        "notices": {},  # keyed by publication number -> no duplicates
    }


def save_state(state):
    # Write to a temp file first so a crash cannot corrupt the checkpoint
    path = checkpoint_path(state["label"])
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(tmp_path, path)


# --------------------------------------------------
# 4. Collect one date window (resumable)
# --------------------------------------------------

def collect_window(label, start, end):
    state = load_state(label, start, end)

    if state["complete"]:
        print(f"[{label}] already complete "
              f"({len(state['notices'])} notices), skipping.")
        return state

    if state["token"]:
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
            # A saved token may have expired: restart this window cleanly
            status = error.response.status_code if error.response else None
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

        time.sleep(PAUSE_BETWEEN_BATCHES)

    # Pause between windows too, so the daily fallback is not bursty
    time.sleep(PAUSE_BETWEEN_BATCHES)
    return state


# --------------------------------------------------
# 5. Build windows
# --------------------------------------------------

def month_windows(start, end):
    windows = []
    year, month = start.year, start.month
    while date(year, month, 1) <= end:
        first = max(date(year, month, 1), start)
        last_day = calendar.monthrange(year, month)[1]
        last = min(date(year, month, last_day), end)
        windows.append((f"{year}-{month:02d}", first, last))
        month += 1
        if month == 13:
            month, year = 1, year + 1
    return windows


def day_windows(start, end):
    windows = []
    day = start
    while day <= end:
        windows.append((day.strftime("%Y-%m-%d"), day, day))
        day += timedelta(days=1)
    return windows


# --------------------------------------------------
# 6. Collect everything and reconcile with API totals
# --------------------------------------------------

all_notices = {}
reconciliation = []

for label, start, end in month_windows(START_DATE, END_DATE):

    month_state = collect_window(label, start, end)
    month_notices = dict(month_state["notices"])
    api_total = month_state["total"]
    method = "month"

    if len(month_notices) != api_total:
        print(f"[{label}] MISMATCH: API says {api_total}, "
              f"collected {len(month_notices)}. Retrying by day...")

        daily_total = 0
        for day_label, day_start, day_end in day_windows(start, end):
            day_state = collect_window(day_label, day_start, day_end)
            daily_total += day_state["total"] or 0
            month_notices.update(day_state["notices"])

        method = f"month+day (daily API total {daily_total})"

    all_notices.update(month_notices)

    status = "OK" if len(month_notices) == api_total else "CHECK"
    reconciliation.append({
        "window": label,
        "api_total": api_total,
        "collected": len(month_notices),
        "difference": (api_total or 0) - len(month_notices),
        "method": method,
        "status": status,
    })


print("\n" + "=" * 60)
print("RECONCILIATION")
print("=" * 60)
for row in reconciliation:
    print(f"{row['window']}: API {row['api_total']}, "
          f"collected {row['collected']}, "
          f"diff {row['difference']}, {row['status']} ({row['method']})")

total_api = sum(r["api_total"] or 0 for r in reconciliation)
print("\nAPI total (sum of windows):", total_api)
print("Unique notices collected:", len(all_notices))
print("Still missing:", total_api - len(all_notices))

with open(RECONCILIATION_CSV, "w", newline="", encoding="utf-8-sig") as f:
    writer = csv.DictWriter(f, fieldnames=reconciliation[0].keys())
    writer.writeheader()
    writer.writerows(reconciliation)


# --------------------------------------------------
# 7. Process notices and export CSV (after collection)
# --------------------------------------------------

cpv_dictionary = load_cpv(CPV_FILE)
print("\nCPV classifications loaded:", len(cpv_dictionary))


def country_names(value):
    if isinstance(value, str):
        value = [value]
    names = []
    for code in dict.fromkeys(value or ["Unknown"]):
        info = pycountry.countries.get(alpha_3=code)
        names.append(info.name if info else code)
    return ", ".join(names)


def buyer_name(buyers):
    buyer = buyers.get("eng")
    if not buyer:
        buyer = next(iter(buyers.values()), ["Unknown buyer"])
    if isinstance(buyer, list):
        buyer = ", ".join(buyer)
    return buyer


rows = []

for notice in all_notices.values():
    cpv_codes = list(dict.fromkeys(notice.get("classification-cpv", [])))
    descriptions = [
        cpv_dictionary.get(code.split("-")[0], "Description unavailable")
        for code in cpv_codes
    ]

    rows.append({
        "publication_number": notice.get("publication-number"),
        "publication_date": notice.get("publication-date"),
        "notice_title": notice.get("notice-title", {}).get(
            "eng", "English title unavailable"),
        "buyer": buyer_name(notice.get("buyer-name", {})),
        "country": country_names(notice.get("buyer-country")),
        "cpv_codes": ", ".join(cpv_codes),
        "cpv_descriptions": "; ".join(descriptions),
    })

rows.sort(key=lambda r: r["publication_date"] or "", reverse=True)

if rows:
    with open(OUTPUT_CSV, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    print(f"\n{len(rows)} rows saved to {OUTPUT_CSV}")
else:
    print("\nNo valid notices were available to save.")