# European Public Procurement Data Pipeline and Defence Tracker

A local data pipeline and dashboard for European public procurement notices
published on [TED (Tenders Electronic Daily)](https://ted.europa.eu), using
the official [TED Search API](https://docs.ted.europa.eu/api/latest/search.html).

The pipeline collects **all** TED notices, not only defence. Defence is a
research filter applied afterwards, so any sector can be analysed by CPV
classification without rebuilding the collection.

## What it does

```
TED Search API
  -> ingestion (one publication day at a time, reconciled against API totals)
  -> raw_notices        append-only raw JSON, content-hashed (DuckDB)
  -> transform          notices, notice_cpv, cpv_reference
  -> classify           notice_defence (research filter with evidence)
  -> Streamlit dashboard
```

Everything is stored in one local DuckDB file: `data/pipeline.duckdb`
(about 1.4 GB for 2025–2026). Data files are not committed to Git.

## Setup (Windows)

Requires Python 3.11 or newer.

```
git clone https://github.com/navieiin/european-defence-procurement-tracker.git
cd european-defence-procurement-tracker
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

The commands below call `.venv\Scripts\python.exe` directly, which works in
both Command Prompt and PowerShell without activating the environment.

## Usage

| Step | Command | Notes |
|---|---|---|
| Historical collection | `.venv\Scripts\python.exe pipeline.py ingest-backfill --start 2025-01-01` | ~30 s per working day; 2025–2026 took ~4.5 h. Safe to interrupt and re-run: complete days are skipped. |
| Collection status | `.venv\Scripts\python.exe pipeline.py ingest-status` | Complete days, recent runs, days needing attention |
| Clean tables | `.venv\Scripts\python.exe pipeline.py transform` | Rebuilds `notices`, `notice_cpv`, `cpv_reference` (~30 s) |
| Defence classification | `.venv\Scripts\python.exe pipeline.py classify` | First run ~10 min (TED full-text queries), later runs ~2 min |
| Regular update | `.venv\Scripts\python.exe pipeline.py update` | `ingest-update` + `transform` + `classify` |
| Dashboard | `.venv\Scripts\python.exe -m streamlit run app.py` | Opens in the browser; Ctrl+C to stop |
| Tests | `.venv\Scripts\python.exe -m unittest discover -s tests -t .` | Offline; no API calls |

**DuckDB allows only one writer.** Close the dashboard before running
`update`, `transform` or `classify`.

### Automatic updates

`run_update.bat` runs `pipeline.py update` and appends output to
`data\logs\update.log`. To run it every 4 hours with Windows Task Scheduler:

```
schtasks /Create /TN "TED procurement update" /TR "\"%CD%\run_update.bat\"" /SC HOURLY /MO 4 /ST 08:00
```

TED publishes once per working day, so this keeps the data within hours of
TED. If the database is in use, the run exits with code 2 and retries at the
next scheduled time.

## Configuration

`config/pipeline.toml`:

- `[ingest] query_filter`: empty collects every notice; a TED expert query
  (e.g. `FT=defence`) narrows the collection scope.
- `[ingest] fields`: fields requested from the API. Changing fields or the
  query changes the collection *signature*, so previously complete days are
  collected again.
- `[ingest] refresh_days`: how many recent days `update` always re-checks.

## Data model

| Table | Content |
|---|---|
| `raw_notices` | One row per stored notice version: JSON as returned by the API (the per-language `links` URLs are replaced by `links_languages`; the URLs follow a fixed pattern and can be rebuilt), run ID, fetch time, content hash. Append-only. |
| `ingestion_runs`, `ingestion_windows`, `ingestion_pages` | Run log: API totals, notices collected / new / changed / unchanged, retries, errors |
| `cpv_reference` | Official CPV 2008 codes with English description, level (division → group → class → category → subcategory) and parent |
| `notices` | One row per publication number (latest stored version): dates, title, buyer names and country, notice/form/procedure type, legal basis, values, change-notice fields, CPV codes |
| `notice_cpv` | One row per notice and distinct CPV code, with division/group/class/category codes (many-to-many) |
| `notice_defence` | Defence category and the evidence behind it, per notice |
| `fulltext_matches`, `fulltext_windows` | Publication numbers matching the TED full-text defence query, reconciled per month |

## Data reliability

- A day is marked complete only if the number of unique publication numbers
  collected equals TED's `totalNoticeCount` and the total did not change
  during paging.
- Re-collected notices are stored again only if their content changed
  (content hash), so history is kept without duplicates.
- API calls retry on HTTP 429/5xx, timeouts and connection errors with
  exponential backoff and `Retry-After`.
- Verified on 2025-01-01 to 2026-11-27: 696 of 696 days complete,
  1,699,275 notices. An earlier, independent defence-only collection
  (54,707 notices) is fully contained in the new collection.

## Defence classification

`notice_defence` is a transparent research filter, not an official label.
Each signal is stored as its own column; the first rule that applies sets
the category (rules in `src/classify.py`, version stored per row).

| Category | Rule |
|---|---|
| `1_military` | A CPV code from an explicit list of military codes (weapons and ammunition, military vehicles, warships, military aircraft and missiles, military electronics, military R&D, repair of military items, …) |
| `2_defence_related` | A defence buyer (name patterns for defence ministries, armed forces and their agencies in many languages) or Directive 2009/81/EC |
| `3_security_dual_use` | Security, police or emergency CPV codes, or police/gendarmerie bodies with military status. **Needs review.** |
| `4_mentions_defence` | Only evidence: TED full-text search finds defence terms in the notice. **Needs review.** |
| `none` | No evidence |

## Known limitations

- Buyers are identified by name only; the same organisation can appear
  under name variants.
- Values are reported only for some notices, in mixed currencies, and
  framework agreements can inflate totals. They are not total spending.
- Titles are available in English (TED translates them); buyer names are
  usually in the original language only. Procedure descriptions are not
  collected yet, so keyword rules cannot see them (the TED full-text match
  partly covers this).
- About 330 notices are business-register notices (form type `bri`), not
  procurement. The dashboard excludes them by default.
- Defence categories 3 and 4 are candidates for review, not established
  defence procurement.

## Repository status

The current pipeline is `pipeline.py`, `src/`, `app.py` and `tests/`.
Earlier experimental scripts (`main.py`, `version2.py`, `ted_collector.py`,
`builddatabase.py`, `dashboard.py` and small check scripts) are kept for
reference and are not part of the pipeline.
