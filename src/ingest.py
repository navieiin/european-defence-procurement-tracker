"""
Ingestion: collect TED notices one publication day at a time and store
them in the database.

Raw layer (append-only; rows are never updated or deleted):
  raw_notices      one row per notice per collection run, holding the notice
                   JSON exactly as returned, except that "links" is replaced
                   by "links_languages" (see compact_links)
  ingestion_pages  one row per API page (count, API total, next token yes/no)

Ingestion log:
  ingestion_runs     one row per run
  ingestion_windows  one row per day per run, with the reconciliation result

Deduplication: every notice gets a content_hash (SHA-256 of its JSON with
sorted keys). When a day is collected again, a notice is stored only if this
scope has never stored that publication number with that exact content, so
re-polling recent days adds rows only for new or changed notices. Each page
and day still records how many notices the API returned, so reconciliation
always uses the full count, not just what was stored.

A day is "complete" only when the number of unique publication numbers
collected equals the API's totalNoticeCount, the total did not change
during paging, and every notice had a publication number.
"""

import hashlib
import json
import time
import uuid
from datetime import datetime, timedelta, timezone

import pandas as pd

from src.ted_api import TedApiError

SCHEMA = [
    """
    CREATE TABLE IF NOT EXISTS raw_notices (
        run_id             VARCHAR,
        scope              VARCHAR,
        day                DATE,
        page               INTEGER,
        position           INTEGER,
        fetched_at         TIMESTAMP,
        publication_number VARCHAR,
        notice             JSON,
        content_hash       VARCHAR
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ingestion_pages (
        run_id       VARCHAR,
        scope        VARCHAR,
        day          DATE,
        page         INTEGER,
        fetched_at   TIMESTAMP,
        notice_count INTEGER,
        stored_count INTEGER,
        api_total    BIGINT,
        has_next     BOOLEAN,
        PRIMARY KEY (run_id, scope, day, page)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ingestion_runs (
        run_id          VARCHAR PRIMARY KEY,
        mode            VARCHAR,
        scope           VARCHAR,
        signature       VARCHAR,
        query_filter    VARCHAR,
        started_at      TIMESTAMP,
        finished_at     TIMESTAMP,
        days_requested  INTEGER,
        days_complete   INTEGER,
        days_mismatch   INTEGER,
        days_failed     INTEGER,
        notices_fetched BIGINT,
        notices_stored  BIGINT,
        http_requests   INTEGER,
        retries         INTEGER,
        status          VARCHAR,
        error           VARCHAR
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ingestion_windows (
        run_id           VARCHAR,
        scope            VARCHAR,
        signature        VARCHAR,
        day              DATE,
        query            VARCHAR,
        started_at       TIMESTAMP,
        finished_at      TIMESTAMP,
        api_total_first  BIGINT,
        api_total_last   BIGINT,
        pages            INTEGER,
        notices_fetched  BIGINT,
        unique_notices   BIGINT,
        duplicates       BIGINT,
        missing_ids      BIGINT,
        stored_new       BIGINT,
        stored_changed   BIGINT,
        unchanged        BIGINT,
        status           VARCHAR,
        error            VARCHAR,
        PRIMARY KEY (run_id, scope, day)
    )
    """,
]

RAW_COLUMNS = ["run_id", "scope", "day", "page", "position", "fetched_at",
               "publication_number", "notice", "content_hash"]


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def create_schema(con):
    for statement in SCHEMA:
        con.execute(statement)


def signature(settings):
    """Fingerprint of what is being collected. If the query or fields change,
    previously complete days no longer count as complete."""
    text = json.dumps([settings["query_filter"], settings["api_scope"],
                       sorted(settings["fields"])])
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


def build_query(query_filter, day):
    day_clause = f"publication-date = {day.strftime('%Y%m%d')}"
    if query_filter.strip():
        return f"({query_filter}) AND {day_clause}"
    return day_clause


def compact_links(notice):
    """TED returns ~120 document URLs per notice (about 45% of its size).
    Every one follows a fixed pattern (verified on 2,341 notices, 0
    exceptions), e.g. https://ted.europa.eu/{lang}/notice/{pn}/pdf, so only
    the available formats and languages are kept. Nothing is lost."""
    links = notice.get("links")
    if not isinstance(links, dict):
        return notice
    compact = {k: v for k, v in notice.items() if k != "links"}
    compact["links_languages"] = {
        fmt: sorted(langs) if isinstance(langs, dict) else langs
        for fmt, langs in links.items()
    }
    return compact


def content_hash(notice_json):
    return hashlib.sha256(notice_json.encode("utf-8")).hexdigest()[:32]


def known_hashes(con, scope, day):
    """publication number -> set of content hashes already stored."""
    known = {}
    rows = con.execute(
        "SELECT DISTINCT publication_number, content_hash FROM raw_notices "
        "WHERE scope = ? AND day = ?", [scope, day]).fetchall()
    for number, digest in rows:
        known.setdefault(number, set()).add(digest)
    return known


def store_page(con, run_id, scope, day, page_number, fetched_at, notices,
               api_total, has_next, known):
    """Stores the page's new or changed notices plus a page record.
    Updates `known` in place and returns (new, changed, unchanged)."""
    rows = []
    new = changed = unchanged = 0
    for position, notice in enumerate(notices, start=1):
        number = notice.get("publication-number")
        notice_json = json.dumps(compact_links(notice), ensure_ascii=False,
                                 sort_keys=True)
        digest = content_hash(notice_json)
        previous = known.get(number)
        if previous and digest in previous:
            unchanged += 1
            continue
        if previous:
            changed += 1
        else:
            new += 1
        known.setdefault(number, set()).add(digest)
        rows.append([run_id, scope, day, page_number, position, fetched_at,
                     number, notice_json, digest])

    con.execute("BEGIN TRANSACTION")
    try:
        if rows:
            frame = pd.DataFrame(rows, columns=RAW_COLUMNS)
            con.register("page_frame", frame)
            con.execute("INSERT INTO raw_notices SELECT * FROM page_frame")
            con.unregister("page_frame")
        con.execute(
            "INSERT INTO ingestion_pages VALUES (?,?,?,?,?,?,?,?,?)",
            [run_id, scope, day, page_number, fetched_at, len(notices),
             len(rows), api_total, has_next],
        )
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return new, changed, unchanged


def collect_day(client, con, settings, run_id, day, sleep=time.sleep):
    scope = settings["scope_name"]
    query = build_query(settings["query_filter"], day)
    started_at = utc_now()
    token = None
    pages = fetched = duplicates = missing_ids = 0
    seen = set()
    total_first = total_last = None
    error = None
    new = changed = unchanged = 0
    known = known_hashes(con, scope, day)

    try:
        while True:
            payload = {
                "query": query,
                "fields": settings["fields"],
                "limit": settings["page_size"],
                "scope": settings["api_scope"],
                "paginationMode": "ITERATION",
            }
            if token:
                payload["iterationNextToken"] = token

            data = client.search(payload)
            fetched_at = utc_now()
            if data.get("timedOut"):
                raise TedApiError("API response reported timedOut=true")

            pages += 1
            total_last = data.get("totalNoticeCount")
            if total_first is None:
                total_first = total_last
            notices = data.get("notices", [])
            token = data.get("iterationNextToken")

            page_counts = store_page(con, run_id, scope, day, pages,
                                     fetched_at, notices, total_last,
                                     bool(token), known)
            new += page_counts[0]
            changed += page_counts[1]
            unchanged += page_counts[2]

            for notice in notices:
                number = notice.get("publication-number")
                if not number:
                    missing_ids += 1
                elif number in seen:
                    duplicates += 1
                else:
                    seen.add(number)
            fetched += len(notices)

            if not notices or not token:
                break
            sleep(settings["pause_seconds"])

        complete = (total_first == total_last == len(seen)
                    and missing_ids == 0)
        status = "complete" if complete else "mismatch"
    except TedApiError as exc:
        status, error = "failed", str(exc)

    window = {
        "day": day, "api_total_first": total_first,
        "api_total_last": total_last, "pages": pages,
        "notices_fetched": fetched, "unique_notices": len(seen),
        "duplicates": duplicates, "missing_ids": missing_ids,
        "stored_new": new, "stored_changed": changed, "unchanged": unchanged,
        "status": status, "error": error,
    }
    con.execute(
        "INSERT INTO ingestion_windows VALUES "
        "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [run_id, scope, signature(settings), day, query, started_at,
         utc_now(), total_first, total_last, pages, fetched, len(seen),
         duplicates, missing_ids, new, changed, unchanged, status, error],
    )
    return window


# --------------------------------------------------
# Which days to collect
# --------------------------------------------------

def date_range(start, end):
    day = start
    while day <= end:
        yield day
        day += timedelta(days=1)


def complete_days(con, settings):
    rows = con.execute(
        "SELECT DISTINCT day FROM ingestion_windows "
        "WHERE scope = ? AND signature = ? AND status = 'complete'",
        [settings["scope_name"], signature(settings)],
    ).fetchall()
    return {row[0] for row in rows}


def backfill_days(start, end, done, force=False):
    return [d for d in date_range(start, end) if force or d not in done]


def update_days(today, refresh_days, done):
    """Recent days are always re-collected (late publications); days after
    the last complete day that are still missing are collected too."""
    if not done:
        raise ValueError("No complete days yet for this scope. "
                         "Run a backfill first.")
    watermark = max(done)
    days = set(date_range(today - timedelta(days=refresh_days), today))
    days |= {d for d in date_range(watermark + timedelta(days=1), today)
             if d not in done}
    return sorted(days)


# --------------------------------------------------
# A run
# --------------------------------------------------

def run_ingest(client, con, settings, days, mode, sleep=time.sleep):
    run_id = utc_now().strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:6]
    con.execute(
        "INSERT INTO ingestion_runs (run_id, mode, scope, signature, "
        "query_filter, started_at, days_requested, status) "
        "VALUES (?,?,?,?,?,?,?,?)",
        [run_id, mode, settings["scope_name"], signature(settings),
         settings["query_filter"], utc_now(), len(days), "running"],
    )
    print(f"Run {run_id}: {mode}, {len(days)} day(s), scope "
          f"'{settings['scope_name']}'")

    counts = {"complete": 0, "mismatch": 0, "failed": 0}
    fetched = stored = 0
    consecutive_failures = 0
    status, error = "finished", None

    try:
        for day in days:
            window = collect_day(client, con, settings, run_id, day, sleep)
            counts[window["status"]] += 1
            fetched += window["notices_fetched"]
            stored += window["stored_new"] + window["stored_changed"]
            print(f"  {day}: {window['status']:<8} api {window['api_total_first']}, "
                  f"unique {window['unique_notices']}, pages {window['pages']}, "
                  f"stored new {window['stored_new']} / changed "
                  f"{window['stored_changed']} / unchanged {window['unchanged']}"
                  + (f"  ERROR {window['error']}" if window["error"] else ""))

            if window["status"] == "failed":
                consecutive_failures += 1
                if consecutive_failures >= settings["max_consecutive_failed_days"]:
                    status = "aborted"
                    error = (f"{consecutive_failures} consecutive days failed; "
                             f"last error: {window['error']}")
                    break
            else:
                consecutive_failures = 0
            sleep(settings["pause_seconds"])
    except BaseException as exc:          # Ctrl+C or unexpected crash
        status, error = "interrupted", f"{type(exc).__name__}: {exc}"
        raise
    finally:
        con.execute(
            "UPDATE ingestion_runs SET finished_at = ?, days_complete = ?, "
            "days_mismatch = ?, days_failed = ?, notices_fetched = ?, "
            "notices_stored = ?, http_requests = ?, retries = ?, status = ?, "
            "error = ? WHERE run_id = ?",
            [utc_now(), counts["complete"], counts["mismatch"],
             counts["failed"], fetched, stored, client.requests_made,
             client.retries,
             status, error, run_id],
        )

    print(f"Run {run_id} {status}: {counts['complete']} complete, "
          f"{counts['mismatch']} mismatch, {counts['failed']} failed, "
          f"{fetched} notices fetched, {stored} stored, "
          f"{client.requests_made} requests, "
          f"{client.retries} retries")
    return run_id, status, counts


def status_report(con, settings, limit=5):
    runs = con.execute(
        "SELECT run_id, mode, status, days_requested, days_complete, "
        "days_mismatch, days_failed, notices_fetched, notices_stored, retries "
        "FROM ingestion_runs WHERE scope = ? ORDER BY started_at DESC LIMIT ?",
        [settings["scope_name"], limit],
    ).fetchall()
    # Days that have been attempted but never completed under this signature
    open_days = con.execute(
        "SELECT day, max(api_total_first), max(unique_notices), "
        "string_agg(DISTINCT status, ',') FROM ingestion_windows "
        "WHERE scope = ? AND signature = ? GROUP BY day "
        "HAVING NOT bool_or(status = 'complete') ORDER BY day",
        [settings["scope_name"], signature(settings)],
    ).fetchall()
    done = complete_days(con, settings)
    return runs, open_days, done
