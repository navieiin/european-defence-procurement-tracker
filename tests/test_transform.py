"""
Offline tests for the transformation layer.

Run from the project folder:
    python -m unittest discover -s tests -t . -v
"""

import json
import os
import tempfile
import unittest
from datetime import date, datetime

import duckdb
import pandas as pd

from src import ingest, transform

CPV_XML = """<?xml version="1.0" encoding="UTF-8"?>
<CPV_CODE>
  <CPV CODE="35000000-4"><TEXT LANG="EN">Security, fire-fighting, police and defence equipment</TEXT></CPV>
  <CPV CODE="35600000-2"><TEXT LANG="EN">Military aircrafts, missiles and spacecraft</TEXT></CPV>
  <CPV CODE="35610000-5"><TEXT LANG="EN">Military aircraft</TEXT></CPV>
  <CPV CODE="35611000-2"><TEXT LANG="EN">Fighter aircraft</TEXT></CPV>
  <CPV CODE="35611100-3"><TEXT LANG="EN">Jet fighters</TEXT></CPV>
  <CPV CODE="72000000-5"><TEXT LANG="EN">IT services</TEXT></CPV>
</CPV_CODE>
"""


def raw_row(run_id, fetched_at, number, notice):
    notice = {"publication-number": number, **notice}
    text = json.dumps(notice, sort_keys=True)
    return (run_id, "all", date(2026, 11, 3), 1, 1, fetched_at, number, text,
            ingest.content_hash(text))


class TransformTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.xml = os.path.join(cls.tmp.name, "cpv.xml")
        with open(cls.xml, "w", encoding="utf-8") as f:
            f.write(CPV_XML)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_cpv_levels_and_parents(self):
        ref = transform.load_cpv_reference(self.xml).set_index("cpv_code")
        self.assertEqual(ref.loc["35000000", "level"], "division")
        self.assertEqual(ref.loc["35600000", "level"], "group")
        self.assertEqual(ref.loc["35610000", "level"], "class")
        self.assertEqual(ref.loc["35611000", "level"], "category")
        self.assertEqual(ref.loc["35611100", "level"], "subcategory")
        self.assertEqual(ref.loc["35611100", "parent_code"], "35611000")
        self.assertEqual(ref.loc["35600000", "parent_code"], "35000000")
        self.assertTrue(pd.isna(ref.loc["35000000", "parent_code"]))

    def test_notices_and_cpv_links(self):
        con = duckdb.connect(":memory:")
        ingest.create_schema(con)
        rows = [
            # notice 1: two versions stored; the later one must win
            raw_row("r1", datetime(2026, 11, 3, 8), "1-2026", {
                "notice-title": {"eng": "Old title"},
                "classification-cpv": ["72000000"]}),
            raw_row("r2", datetime(2026, 11, 3, 9), "1-2026", {
                "publication-date": "2026-11-03+01:00",
                "notice-title": {"deu": "Kampfjets", "eng": "Jet fighters"},
                "buyer-name": {"deu": ["Bundesamt X"]},
                "buyer-country": ["DEU"],
                "form-type": "competition",
                "classification-cpv": ["35611100", "35611100", "99999999"]}),
            # notice 2: no English title, single-value fields, no CPV
            raw_row("r1", datetime(2026, 11, 3, 8), "2-2026", {
                "publication-date": "2026-11-03Z",
                "notice-title": {"fra": "Titre"},
                "buyer-country": "FRA"}),
        ]
        con.executemany(
            "INSERT INTO raw_notices VALUES (?,?,?,?,?,?,?,?,?)", rows)

        results = transform.run_transform(con, self.xml)

        n1 = con.execute(
            "SELECT title, title_is_english, buyer_names, buyer_country, "
            "publication_date, versions_stored, cpv_count, run_id "
            "FROM notices WHERE publication_number = '1-2026'").fetchone()
        self.assertEqual(n1, ("Jet fighters", True, ["Bundesamt X"], "DEU",
                              date(2026, 11, 3), 2, 2, "r2"))

        n2 = con.execute(
            "SELECT title, title_is_english, buyer_country, cpv_count "
            "FROM notices WHERE publication_number = '2-2026'").fetchone()
        self.assertEqual(n2, ("Titre", False, "FRA", 0))

        links = con.execute(
            "SELECT cpv_code, class_code, in_cpv_reference FROM notice_cpv "
            "ORDER BY cpv_code").fetchall()
        self.assertEqual(links, [("35611100", "35610000", True),
                                 ("99999999", "99990000", False)])

        self.assertEqual(results["notices"], 2)
        self.assertEqual(results["CPV codes not in official reference"], 1)
        self.assertEqual(results["no CPV code"], 1)
        con.close()


if __name__ == "__main__":
    unittest.main()
