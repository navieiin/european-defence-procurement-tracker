"""
Transformation: rebuild the clean tables from raw_notices.

  cpv_reference  official CPV 2008 codes (EN descriptions) with hierarchy
  notices        one row per publication number (latest stored version)
  notice_cpv     one row per notice and distinct CPV code (many-to-many)

The tables are fully rebuilt on every run from raw_notices, so the result
is deterministic and raw data is never modified. Original values are kept
where a cleaned value could lose information (e.g. publication_date_raw).
"""

import xml.etree.ElementTree as ET

import pandas as pd

LEVELS = {2: "division", 3: "group", 4: "class", 5: "category"}


def cpv_level(code):
    """Number of significant leading digits decides the level:
    03000000 division, 03100000 group, 03110000 class, 03111000 category,
    anything more specific is a subcategory."""
    significant = len(code.rstrip("0"))
    if significant <= 2:
        return "division"
    return LEVELS.get(significant, "subcategory")


def load_cpv_reference(xml_path):
    root = ET.parse(xml_path).getroot()
    rows = {}
    for element in root.findall(".//CPV"):
        full = element.get("CODE")
        english = next((t.text.strip() for t in element.findall("TEXT")
                        if t.get("LANG") == "EN" and t.text), None)
        rows[full.split("-")[0]] = (full, english)

    records = []
    for code, (full, description) in rows.items():
        parent = None
        for keep in range(len(code.rstrip("0")) - 1, 1, -1):
            candidate = code[:keep] + "0" * (8 - keep)
            if candidate in rows and candidate != code:
                parent = candidate
                break
        records.append({
            "cpv_code": code,
            "cpv_code_full": full,
            "description": description,
            "level": cpv_level(code),
            "division_code": code[:2] + "000000",
            "group_code": code[:3] + "00000",
            "class_code": code[:4] + "0000",
            "category_code": code[:5] + "000",
            "parent_code": parent,
        })
    return pd.DataFrame(records)


# Turns a small JSON value that may be a list, a single value or missing
# into a list of strings.
MACROS = """
CREATE OR REPLACE TEMP MACRO jl(v) AS
    CASE WHEN v IS NULL OR json_type(v) = 'NULL' THEN []
         WHEN json_type(v) = 'ARRAY' THEN json_extract_string(v, '$[*]')
         ELSE [json_extract_string(v, '$')]
    END;
CREATE OR REPLACE TEMP MACRO jf(v) AS jl(v)[1];
"""

# Only the row id of the latest stored version is materialised; the JSON is
# read from raw_notices through the view, so memory use stays small.
LATEST = """
CREATE OR REPLACE TEMP TABLE latest_keys AS
SELECT arg_max(rowid, fetched_at) AS raw_rowid,
       count(*) AS versions_stored
FROM raw_notices
WHERE publication_number IS NOT NULL
GROUP BY publication_number;

CREATE OR REPLACE TEMP VIEW latest AS
SELECT rowid AS raw_rowid, * FROM raw_notices
WHERE rowid IN (SELECT raw_rowid FROM latest_keys);
"""

# Each notice's JSON is parsed once: all needed fields are pulled out in a
# single json_extract call (f[1], f[2], ... in this order), then cleaned.
FIELDS = [
    "notice-identifier", "notice-version", "publication-date",
    "dispatch-date", "notice-title", "buyer-name", "buyer-country",
    "buyer-legal-type", "notice-type", "form-type", "procedure-type",
    "contract-nature", "legal-basis", "place-of-performance",
    "total-value", "total-value-cur", "estimated-value-proc",
    "estimated-value-cur-proc", "change-notice-version-identifier",
    "change-reason-code", "modification-previous-notice-identifier",
    "classification-cpv",
]
PATHS = "[" + ", ".join(f"""'$."{name}"'""" for name in FIELDS) + "]"

NOTICES = f"""
CREATE OR REPLACE TABLE notices AS
WITH x AS (
    SELECT publication_number, raw_rowid, scope, day, run_id,
           fetched_at, content_hash,
           json_extract(notice, {PATHS}) AS f
    FROM latest
)
SELECT
    publication_number,
    jf(f[1])                                      AS notice_identifier,
    TRY_CAST(jf(f[2]) AS INTEGER)                 AS notice_version,
    TRY_CAST(left(jf(f[3]), 10) AS DATE)          AS publication_date,
    jf(f[3])                                      AS publication_date_raw,
    TRY_CAST(left(jf(f[4]), 10) AS DATE)          AS dispatch_date,
    coalesce(json_extract_string(f[5], '$.eng'),
             json_extract_string(f[5], '$.*')[1]) AS title,
    json_extract_string(f[5], '$.eng') IS NOT NULL AS title_is_english,
    -- buyer names are usually only in the original language
    CASE WHEN json_exists(f[6], '$.eng')
         THEN jl(json_extract(f[6], '$.eng'))
         ELSE jl(json_extract(f[6], '$.*')[1])
    END                                           AS buyer_names,
    list_distinct(jl(f[7]))                       AS buyer_countries,
    jf(f[7])                                      AS buyer_country,
    list_distinct(jl(f[8]))                       AS buyer_legal_types,
    jf(f[9])                                      AS notice_type,
    jf(f[10])                                     AS form_type,
    jf(f[11])                                     AS procedure_type,
    list_distinct(jl(f[12]))                      AS contract_natures,
    list_distinct(jl(f[13]))                      AS legal_bases,
    list_distinct(jl(f[14]))                      AS places_of_performance,
    TRY_CAST(jf(f[15]) AS DOUBLE)                 AS total_value,
    jf(f[16])                                     AS total_value_currency,
    TRY_CAST(jf(f[17]) AS DOUBLE)                 AS estimated_value,
    jf(f[18])                                     AS estimated_value_currency,
    jf(f[19])                                     AS changes_notice_version,
    jf(f[20])                                     AS change_reason_code,
    jf(f[21])                                     AS modifies_notice,
    list_distinct(jl(f[22]))                      AS cpv_codes,
    len(list_distinct(jl(f[22])))                 AS cpv_count,
    k.versions_stored,
    scope, day AS collected_for_day, run_id, fetched_at, content_hash
FROM x
JOIN latest_keys k USING (raw_rowid)
"""

# Built from the (already de-duplicated) cpv_codes column of notices, so the
# raw JSON is not parsed again. One row per notice and distinct CPV code;
# the hierarchy columns allow filtering by division/group/class/category.
NOTICE_CPV = """
CREATE OR REPLACE TABLE notice_cpv AS
WITH codes AS (
    SELECT publication_number, unnest(cpv_codes) AS cpv_code
    FROM notices
)
SELECT c.publication_number,
       c.cpv_code,
       left(c.cpv_code, 2) || '000000' AS division_code,
       left(c.cpv_code, 3) || '00000'  AS group_code,
       left(c.cpv_code, 4) || '0000'   AS class_code,
       left(c.cpv_code, 5) || '000'    AS category_code,
       r.cpv_code IS NOT NULL         AS in_cpv_reference
FROM codes c
LEFT JOIN cpv_reference r USING (cpv_code)
"""

CHECKS = {
    "notices": "SELECT count(*) FROM notices",
    "raw rows without publication number":
        "SELECT count(*) FROM raw_notices WHERE publication_number IS NULL",
    "notices with more than one stored version":
        "SELECT count(*) FROM notices WHERE versions_stored > 1",
    "missing or invalid publication date":
        "SELECT count(*) FROM notices WHERE publication_date IS NULL",
    "publication date differs from collection day":
        "SELECT count(*) FROM notices WHERE publication_date <> collected_for_day",
    "no title": "SELECT count(*) FROM notices WHERE title IS NULL",
    "title not available in English":
        "SELECT count(*) FROM notices WHERE NOT title_is_english",
    "no buyer name":
        "SELECT count(*) FROM notices WHERE buyer_names IS NULL OR len(buyer_names) = 0",
    "no buyer country": "SELECT count(*) FROM notices WHERE buyer_country IS NULL",
    "no CPV code": "SELECT count(*) FROM notices WHERE cpv_count = 0",
    "notice-CPV links": "SELECT count(*) FROM notice_cpv",
    "distinct CPV codes used": "SELECT count(DISTINCT cpv_code) FROM notice_cpv",
    "CPV codes not in official reference":
        "SELECT count(DISTINCT cpv_code) FROM notice_cpv WHERE NOT in_cpv_reference",
}


def run_transform(con, cpv_xml_path):
    reference = load_cpv_reference(cpv_xml_path)
    con.register("reference_frame", reference)
    con.execute("CREATE OR REPLACE TABLE cpv_reference AS "
                "SELECT * FROM reference_frame")
    con.unregister("reference_frame")

    # Let DuckDB spill to disk instead of failing on a 1.7M-row rebuild
    con.execute("SET preserve_insertion_order = false")
    con.execute("SET memory_limit = '4GB'")
    con.execute(MACROS)
    con.execute(LATEST)
    con.execute(NOTICES)
    con.execute(NOTICE_CPV)

    results = {"CPV reference codes": len(reference)}
    for label, sql in CHECKS.items():
        results[label] = con.execute(sql).fetchone()[0]
    return results
