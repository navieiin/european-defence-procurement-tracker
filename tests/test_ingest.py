"""
Offline tests for the TED client and the day-by-day ingestion.
No network access: the API is replaced by a fake session.

Run from the project folder:
    python -m unittest discover -s tests -v
"""

import json
import unittest
from datetime import date

import duckdb
import requests

from src import ingest
from src.ted_api import TedApiError, TedClient


class FakeResponse:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self.ok = 200 <= status < 300
        self._body = body or {}
        self.headers = headers or {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


class FakeSession:
    """Returns the scripted responses in order; an Exception is raised."""

    def __init__(self, script):
        self.script = list(script)
        self.payloads = []

    def post(self, url, json=None, timeout=None):
        self.payloads.append(json)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def page(numbers, total, token=None):
    body = {"notices": [{"publication-number": n} for n in numbers],
            "totalNoticeCount": total, "timedOut": False}
    if token:
        body["iterationNextToken"] = token
    return FakeResponse(200, body)


SETTINGS = {
    "scope_name": "test", "query_filter": "", "api_scope": "ALL",
    "page_size": 2, "pause_seconds": 0, "max_retries": 3,
    "timeout_seconds": 5, "refresh_days": 3,
    "max_consecutive_failed_days": 3,
    "fields": ["publication-number"],
}


def client_for(script):
    sleeps = []
    client = TedClient(max_retries=3, session=FakeSession(script),
                       sleep=sleeps.append)
    return client, sleeps


class TedClientTests(unittest.TestCase):

    def test_retry_after_header_is_used(self):
        client, sleeps = client_for([
            FakeResponse(429, headers={"Retry-After": "7"}), page(["1-2026"], 1)])
        client.search({})
        self.assertEqual(sleeps, [7])
        self.assertEqual((client.requests_made, client.retries), (2, 1))

    def test_timeouts_and_5xx_back_off_exponentially(self):
        client, sleeps = client_for([
            requests.Timeout(), FakeResponse(503), page([], 0)])
        client.search({})
        self.assertEqual(sleeps, [10, 20])

    def test_gives_up_after_max_retries(self):
        client, sleeps = client_for([FakeResponse(500)] * 4)
        with self.assertRaises(TedApiError):
            client.search({})
        self.assertEqual(len(sleeps), 3)

    def test_bad_request_is_not_retried(self):
        client, sleeps = client_for([FakeResponse(400)])
        with self.assertRaises(TedApiError):
            client.search({})
        self.assertEqual(sleeps, [])


class IngestTests(unittest.TestCase):

    def setUp(self):
        self.con = duckdb.connect(":memory:")
        ingest.create_schema(self.con)

    def tearDown(self):
        self.con.close()

    def collect(self, script, day=date(2026, 11, 3), run_id="r1"):
        client, _ = client_for(script)
        window = ingest.collect_day(client, self.con, SETTINGS, run_id, day,
                                    sleep=lambda s: None)
        return window, client

    def count(self, sql):
        return self.con.execute(sql).fetchone()[0]

    def test_complete_day_stores_pages_and_uses_token(self):
        window, client = self.collect([
            page(["1-2026", "2-2026"], 3, token="T1"), page(["3-2026"], 3)])
        self.assertEqual(window["status"], "complete")
        self.assertEqual(window["pages"], 2)
        self.assertEqual(client.session.payloads[1]["iterationNextToken"], "T1")
        self.assertEqual(client.session.payloads[0]["query"],
                         "publication-date = 20261103")
        self.assertEqual(self.count("SELECT count(*) FROM raw_notices"), 3)
        self.assertEqual(self.count("SELECT count(*) FROM ingestion_pages"), 2)
        stored = self.count("SELECT notice FROM raw_notices WHERE position = 1 "
                            "AND page = 1")
        self.assertEqual(json.loads(stored), {"publication-number": "1-2026"})

    def test_links_are_compacted_without_losing_languages(self):
        notice = {"publication-number": "5-2026",
                  "links": {"pdf": {"ENG": "u1", "DEU": "u2"},
                            "xml": {"MUL": "u3"}}}
        compact = ingest.compact_links(notice)
        self.assertNotIn("links", compact)
        self.assertEqual(compact["links_languages"],
                         {"pdf": ["DEU", "ENG"], "xml": ["MUL"]})

    def test_fewer_notices_than_api_total_is_a_mismatch(self):
        window, _ = self.collect([page(["1-2026", "2-2026"], 5)])
        self.assertEqual(window["status"], "mismatch")

    def test_duplicates_and_missing_ids_are_counted(self):
        window, _ = self.collect([
            page(["1-2026", "1-2026"], 2, token="T"), page([None], 2)])
        self.assertEqual((window["duplicates"], window["missing_ids"]), (1, 1))
        self.assertEqual(window["status"], "mismatch")

    def test_api_failure_marks_day_failed_and_keeps_stored_pages(self):
        window, _ = self.collect([page(["1-2026"], 2, token="T")]
                                 + [FakeResponse(500)] * 4)
        self.assertEqual(window["status"], "failed")
        self.assertEqual(window["pages"], 1)
        self.assertEqual(self.count("SELECT count(*) FROM raw_notices"), 1)

    def test_identical_recollection_stores_nothing_but_still_reconciles(self):
        self.collect([page(["1-2026", "2-2026"], 2)], run_id="r1")
        window, _ = self.collect([page(["1-2026", "2-2026"], 2)], run_id="r2")
        self.assertEqual(window["status"], "complete")
        self.assertEqual((window["stored_new"], window["stored_changed"],
                          window["unchanged"]), (0, 0, 2))
        self.assertEqual(self.count("SELECT count(*) FROM raw_notices"), 2)
        self.assertEqual(self.count(
            "SELECT notice_count FROM ingestion_pages WHERE run_id = 'r2'"), 2)

    def test_changed_notice_is_added_and_old_version_kept(self):
        self.collect([page(["1-2026"], 1)], run_id="r1")
        changed = FakeResponse(200, {
            "notices": [{"publication-number": "1-2026", "notice-title": "new"}],
            "totalNoticeCount": 1})
        window, _ = self.collect([changed], run_id="r2")
        self.assertEqual((window["stored_new"], window["stored_changed"]), (0, 1))
        self.assertEqual(self.count(
            "SELECT count(*) FROM raw_notices WHERE publication_number = '1-2026'"), 2)

    def test_hash_ignores_key_order(self):
        self.collect([FakeResponse(200, {"notices": [
            {"publication-number": "1-2026", "a": 1, "b": 2}],
            "totalNoticeCount": 1})], run_id="r1")
        window, _ = self.collect([FakeResponse(200, {"notices": [
            {"b": 2, "a": 1, "publication-number": "1-2026"}],
            "totalNoticeCount": 1})], run_id="r2")
        self.assertEqual(window["unchanged"], 1)

    def test_complete_days_feed_backfill_and_update(self):
        self.collect([page(["1-2026"], 1)], day=date(2026, 11, 1))
        self.collect([page(["2-2026"], 2)], day=date(2026, 11, 2))  # mismatch
        done = ingest.complete_days(self.con, SETTINGS)
        self.assertEqual(done, {date(2026, 11, 1)})

        todo = ingest.backfill_days(date(2026, 11, 1), date(2026, 11, 3), done)
        self.assertEqual(todo, [date(2026, 11, 2), date(2026, 11, 3)])

        todo = ingest.update_days(date(2026, 11, 10), 3, done)
        self.assertEqual(todo[0], date(2026, 11, 2))   # gap after watermark
        self.assertEqual(todo[-1], date(2026, 11, 10))

    def test_changed_query_invalidates_complete_days(self):
        self.collect([page(["1-2026"], 1)])
        other = dict(SETTINGS, query_filter="FT=defence")
        self.assertEqual(ingest.complete_days(self.con, other), set())
        self.assertEqual(ingest.build_query("FT=defence", date(2026, 1, 5)),
                         "(FT=defence) AND publication-date = 20260105")

    def test_run_aborts_after_consecutive_failures(self):
        client, _ = client_for([FakeResponse(400)] * 5)
        days = [date(2026, 11, d) for d in range(1, 6)]
        _, status, counts = ingest.run_ingest(
            client, self.con, SETTINGS, days, "test", sleep=lambda s: None)
        self.assertEqual(status, "aborted")
        self.assertEqual(counts["failed"], 3)
        self.assertEqual(self.count("SELECT status FROM ingestion_runs"),
                         "aborted")


if __name__ == "__main__":
    unittest.main()
