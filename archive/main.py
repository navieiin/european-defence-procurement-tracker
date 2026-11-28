import requests
import csv
import pycountry
import xml.etree.ElementTree as ET
import time


# --------------------------------------------------
# 1. Load official CPV 2008 classifications
# --------------------------------------------------

cpv_file = "cpv_2008_xml/cpv_2008.xml"

tree = ET.parse(cpv_file)
root = tree.getroot()

cpv_dictionary = {}

for element in root.findall(".//CPV"):

    code = element.get("CODE")

    for text_element in element.findall("TEXT"):

        if text_element.get("LANG") == "EN":

            description = text_element.text.strip()

            clean_code = code.split("-")[0]

            cpv_dictionary[clean_code] = description

print("CPV classifications loaded:", len(cpv_dictionary))


# --------------------------------------------------
# 2. TED Public Procurement Search API
# --------------------------------------------------

url = "https://api.ted.europa.eu/v3/notices/search"

payload = {
    "query": (
        "FT=defence AND "
        "publication-date >= 20260101 AND "
        "publication-date <= 20261127 "
        "SORT BY publication-date DESC"
    ),
    "fields": [
        "publication-number",
        "notice-title",
        "buyer-name",
        "buyer-country",
        "publication-date",
        "classification-cpv"
    ],
    "limit": 250,
    "scope": "ALL",
    "paginationMode": "ITERATION"
}


# --------------------------------------------------
# 3. Retrieve all matching notices
#    using iteration pagination
# --------------------------------------------------

notices = []
iteration_token = None
total_notice_count = 0
page_number = 1

while True:

    # Add continuation token for subsequent requests
    if iteration_token:
        payload["iterationNextToken"] = iteration_token
    else:
        payload.pop("iterationNextToken", None)

    # Retry requests when TED temporarily limits access
    # (respects the Retry-After header; backoff capped at 300 s)

    max_retries = 8

    for attempt in range(max_retries):

        response = requests.post(
            url,
            json=payload,
            timeout=60
        )

        if response.status_code == 429:

            retry_after = response.headers.get("Retry-After")

            if retry_after and retry_after.isdigit():
                wait_time = int(retry_after)
            else:
                wait_time = min(10 * (2 ** attempt), 300)

            print(
                f"Rate limit reached. "
                f"Waiting {wait_time} seconds..."
            )

            time.sleep(wait_time)
            continue

        response.raise_for_status()
        break

    else:
        raise RuntimeError("Maximum retries exceeded.")

    data = response.json()
    print("\nAPI RESPONSE CHECK")
    print("Batch:", page_number)
    print("Notices returned:", len(data.get("notices", [])))
    print("Next token exists:", bool(data.get("iterationNextToken")))
    print("Timed out:", data.get("timedOut"))
    print("Response keys:", data.keys())

    # Check whether the API timed out
    if data.get("timedOut"):
        raise RuntimeError(
            f"TED API timed out on batch {page_number}. "
            "Collection stopped."
        )

    # Read total matching notices
    if page_number == 1:

        total_notice_count = data.get(
            "totalNoticeCount", 0
        )

        print(
            "Total matching notices:",
            total_notice_count
        )

    # Extract current batch
    batch = data.get("notices", [])

    # Stop when no more notices are returned
    if not batch:
        break

    # Add current batch to the complete collection
    notices.extend(batch)

    print(
        f"Batch {page_number}: "
        f"{len(batch)} notices retrieved. "
        f"Total collected: {len(notices)}"
    )

    # Get token for the next batch
    iteration_token = data.get("iterationNextToken")

    # Stop if the API provides no continuation token
    if not iteration_token:
        break

    page_number += 1

    # Short pause between batches to reduce request frequency
    time.sleep(2)


print("\nCollection completed.")
print("Total matching notices:", total_notice_count)
print("Total notices collected:", len(notices))


# --------------------------------------------------
# 3b. Data quality check: duplicate publication numbers
# --------------------------------------------------

publication_numbers = [
    notice.get("publication-number")
    for notice in notices
]

unique_numbers = set(publication_numbers)

print("\nDATA QUALITY CHECK")
print("Total collected:", len(notices))
print("Unique publication numbers:", len(unique_numbers))
print("Duplicates:", len(notices) - len(unique_numbers))


# --------------------------------------------------
# 4. Process all collected notices
# --------------------------------------------------

print("\nTotal notices retrieved:", len(notices))

rows = []

for notice in notices:

    publication_number = notice.get("publication-number")
    publication_date = notice.get("publication-date")

    # Extract English title
    titles = notice.get("notice-title", {})
    title = titles.get("eng", "English title unavailable")

    # Extract buyer name
    buyers = notice.get("buyer-name", {})

    buyer = buyers.get("eng")

    if not buyer:
        buyer = next(iter(buyers.values()), ["Unknown buyer"])

    if isinstance(buyer, list):
        buyer = ", ".join(buyer)

    # Extract country
    country = notice.get("buyer-country", ["Unknown"])

    if isinstance(country, list):

        country_codes = list(dict.fromkeys(country))
        country_names = []

        for code in country_codes:

            country_info = pycountry.countries.get(
                alpha_3=code
            )

            if country_info:
                country_names.append(country_info.name)
            else:
                country_names.append(code)

        country = ", ".join(country_names)

    elif isinstance(country, str):

        country_info = pycountry.countries.get(
            alpha_3=country
        )

        if country_info:
            country = country_info.name

    # Extract CPV classification
    cpv = notice.get("classification-cpv", [])

    if isinstance(cpv, list):
        cpv = list(dict.fromkeys(cpv))

    # Retrieve official English CPV descriptions
    cpv_descriptions = []

    if isinstance(cpv, list):

        for code in cpv:

            clean_code = code.split("-")[0]

            description = cpv_dictionary.get(
                clean_code,
                "Description unavailable"
            )

            cpv_descriptions.append(description)

    # Display notice information
    print("\n-----------------------------")
    print("Publication number:", publication_number)
    print("Publication date:", publication_date)
    print("Notice title:", title)
    print("Buyer:", buyer)
    print("Country:", country)
    print("CPV Classification:", cpv)
    print("CPV Descriptions:", cpv_descriptions)

    # Add notice to rows
    rows.append({
        "publication_number": publication_number,
        "publication_date": publication_date,
        "notice_title": title,
        "buyer": buyer,
        "country": country,
        "cpv_codes": ", ".join(cpv) if isinstance(cpv, list) else cpv,
        "cpv_descriptions": "; ".join(cpv_descriptions)
    })


# --------------------------------------------------
# 5. Save extracted data to CSV
# --------------------------------------------------

print("\nTotal rows prepared for CSV:", len(rows))

if rows:

    with open(
        "procurement_notices.csv",
        "w",
        newline="",
        encoding="utf-8-sig"
    ) as file:

        writer = csv.DictWriter(
            file,
            fieldnames=rows[0].keys()
        )

        writer.writeheader()
        writer.writerows(rows)

    print(
        "\nData successfully saved to "
        "procurement_notices.csv"
    )

else:

    print("\nNo valid notices were available to save.")