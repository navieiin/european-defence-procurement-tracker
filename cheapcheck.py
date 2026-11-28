import calendar, time, requests

URL = "https://api.ted.europa.eu/v3/notices/search"

for month in range(1, 11):
    last = calendar.monthrange(2026, month)[1]
    payload = {
        "query": f"publication-date >= 2026{month:02d}01 AND publication-date <= 2026{month:02d}{last}",
        "fields": ["publication-number"],
        "limit": 1,
        "scope": "ALL",
        "page": 1,
    }
    r = requests.post(URL, json=payload, timeout=60)
    print(f"2026-{month:02d}:", r.json().get("totalNoticeCount"))
    time.sleep(2)