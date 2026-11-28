"""
Defence classification: a research filter on top of the clean tables.
It never changes notices or notice_cpv; results go to notice_defence.

Evidence (each stored as its own column, so every decision is traceable):
  military_cpv     notice has a CPV code from MILITARY_CPV_PREFIXES
  security_cpv     notice has a CPV code from SECURITY_CPV_PREFIXES
  defence_buyer    a buyer name matches DEFENCE_BUYER_PATTERN
                   (and neither NOT_DEFENCE_BUYER_PATTERN nor
                   SECURITY_FORCE_PATTERN)
  security_force_buyer  a buyer is a police / gendarmerie / border-guard /
                   interior-ministry body whose name ALSO matches the defence
                   pattern, i.e. forces with military status (decision
                   2026-11-28: these count as security, not defence).
                   Ordinary police buyers are not flagged.
  defence_directive  legal basis is Directive 2009/81/EC
  fulltext_match   TED full-text search for FULLTEXT_QUERY matches the notice
                   (searches the whole notice text in all languages)

Category (first rule that applies):
  1_military            military_cpv
  2_defence_related     defence_buyer or defence_directive
  3_security_dual_use   security_cpv or security_force_buyer (civil
                        security/police/emergency items or buyers that may
                        also serve defence)
  4_mentions_defence    fulltext_match only: the text mentions defence terms,
                        but no CPV, buyer or legal-basis evidence
  none                  no evidence

Categories 3 and 4 are candidates for review, not established defence
procurement.
"""

import hashlib
import re
import time
import unicodedata
from datetime import date, timedelta

import pandas as pd

from src.ted_api import TedApiError

RULES_VERSION = "2026-11-28.3"

# Explicitly military CPV codes. A prefix covers every code below it
# (e.g. "353" = 353xxxxx); a full 8-digit code covers only itself.
MILITARY_CPV_PREFIXES = [
    "353",       # weapons, ammunition and associated parts
    "354",       # military vehicles and parts
    "355",       # warships and parts
    "356",       # military aircraft, missiles, spacecraft
    "357",       # military electronic systems
    "35811300",  # military uniforms
    "35812",     # combat uniforms
    "35813",     # military helmets
    "75220000",  # defence services (general)
    "75221",     # military defence services
    "73410",     # military research and technology
    "73422", "73423", "73424", "73425", "73426",  # development of military items
    "73432", "73433", "73434", "73435", "73436",  # test/evaluation of military items
    "50620", "50630", "50640", "50650", "50660",  # repair of military items
]

# Security / emergency / police codes: possible dual use, not military.
SECURITY_CPV_PREFIXES = [
    "351",       # emergency and security equipment
    "352",       # police equipment
    "35814",     # gas masks
    "35815",     # garments for anti-ballistic protection
    "797",       # investigation and security services
    "50610",     # repair of security equipment
    "73421", "73431",  # development / testing of security equipment
    "75222",     # civil defence services
]

# Matched against buyer names after accents are removed. Taken from
# archive/builddatabase.py (rules v3), where they were refined on real buyer names.
DEFENCE_BUYER_PATTERN = re.compile(
    r"defen[cs]|defes[ao]|difesa|verteidigung|forsvar|puolustus|"
    r"\bobran|\bobron|\bobramb|"  # word start: not "Dobrany" (Czech town)
    r"armed forces|\barmy\b|\bnavy\b|air force|bundeswehr|bwi gmbh|\bfmv\b|"
    r"zbrojn|wojsk|wojenn|baza logistyczna|baza lotnictwa|milit|"
    r"armee|[ej]ercito|exercito|armada|marinha|estado[ -]?maior|forca aerea|"
    r"kaitse(invest|minist|vae|liit|ressurs)|"
    r"aizsardzibas (minist|logist|spek)|gynybos (resurs|minist)|kariuomen|"
    r"aparar|honved|\bnato\b|"
    r"armasuisse|minarm|\bsid (nord|sud|est|ouest|atlantique)|"
    r"mando de apoyo|jefatura de (asuntos|la seccion|apoyo)|base aerea|"
    r"intendente de|\binta\b|"
    r"bw bekleidung|bwfuhrpark|\bbwi\b|\bum \d{4,5}\b|"
    r"отбран|воен|αμυν",
    re.IGNORECASE,
)
NOT_DEFENCE_BUYER_PATTERN = re.compile(
    r"civil defen[cs]e|civil protection|protection civile|proteccion civil|"
    r"protezione civile|zivilschutz|flood defen[cs]e|sea defen[cs]e|"
    r"coastal defen[cs]e|consumer defen[cs]e|defensor del pueblo",
    re.IGNORECASE,
)

# Police, gendarmerie, border guards and interior ministries, including
# forces with military status (Guardia Civil, Romanian MAI "unitatea
# militara" units). Checked after accent removal.
SECURITY_FORCE_PATTERN = re.compile(
    r"afacerilor interne|ministerul de interne|guardia civil|gendarmer|"
    r"jandarmer|carabinieri|guardia di finanza|border guard|granicz|"
    r"grenzschutz|politia de frontiera|\bpolic(e|ia|ja|ie|ji)\b|\bpolizei|"
    r"\bpolitie|\bpoliisi",
    re.IGNORECASE,
)

DEFENCE_DIRECTIVE = "32009L0081"

FULLTEXT_QUERY = ("FT=(defence OR defense OR military OR militaire OR "
                  "militär OR militare OR militar OR wojsk* OR ammunition OR "
                  "Munition OR Bundeswehr OR Verteidigung)")

SCHEMA = [
    """
    CREATE TABLE IF NOT EXISTS fulltext_matches (
        query_hash         VARCHAR,
        publication_number VARCHAR,
        window_start       DATE,
        fetched_at         TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS fulltext_windows (
        query_hash   VARCHAR,
        query        VARCHAR,
        window_start DATE,
        window_end   DATE,
        api_total    BIGINT,
        collected    BIGINT,
        complete     BOOLEAN,
        fetched_at   TIMESTAMP
    )
    """,
]


def strip_accents(text):
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def is_security_force_buyer(name):
    return bool(SECURITY_FORCE_PATTERN.search(strip_accents(name or "")))


def is_military_status_security_force(name):
    """Police/interior bodies whose names also look like defence buyers
    (e.g. Guardia Civil, Romanian MAI 'unitatea militara'). Only these are
    moved to category 3; ordinary police buyers are not flagged at all."""
    plain = strip_accents(name or "")
    return (bool(SECURITY_FORCE_PATTERN.search(plain))
            and bool(DEFENCE_BUYER_PATTERN.search(plain)))


def is_defence_buyer(name):
    plain = strip_accents(name or "")
    return (bool(DEFENCE_BUYER_PATTERN.search(plain))
            and not NOT_DEFENCE_BUYER_PATTERN.search(plain)
            and not SECURITY_FORCE_PATTERN.search(plain))


def query_hash(query):
    return hashlib.sha1(query.encode("utf-8")).hexdigest()[:12]


# --------------------------------------------------
# Full-text matches from TED (publication numbers only)
# --------------------------------------------------

def month_windows(start, end):
    first = start.replace(day=1)
    while first <= end:
        following = (first + timedelta(days=32)).replace(day=1)
        yield max(first, start), min(following - timedelta(days=1), end)
        first = following


def collect_fulltext(client, con, start, end, query=FULLTEXT_QUERY,
                     refresh_days=45, sleep=time.sleep):
    """Collects publication numbers matching `query`, month by month.
    Complete months are skipped unless they end within refresh_days."""
    for statement in SCHEMA:
        con.execute(statement)
    qhash = query_hash(query)
    done = {row[0] for row in con.execute(
        "SELECT window_start FROM fulltext_windows "
        "WHERE query_hash = ? AND complete", [qhash]).fetchall()}
    recent = date.today() - timedelta(days=refresh_days)
    report = []

    for w_start, w_end in month_windows(start, end):
        if w_start in done and w_end < recent:
            continue
        window_query = (f"({query}) AND publication-date >= "
                        f"{w_start:%Y%m%d} AND publication-date <= {w_end:%Y%m%d}")
        numbers, token, total = set(), None, None
        while True:
            payload = {"query": window_query, "fields": ["publication-number"],
                       "limit": 250, "scope": "ALL",
                       "paginationMode": "ITERATION"}
            if token:
                payload["iterationNextToken"] = token
            data = client.search(payload)
            if data.get("timedOut"):
                raise TedApiError(f"timedOut for window {w_start}")
            if total is None:
                total = data.get("totalNoticeCount")
            page = data.get("notices", [])
            numbers.update(n["publication-number"] for n in page
                           if n.get("publication-number"))
            token = data.get("iterationNextToken")
            if not page or not token:
                break
            sleep(1)

        fetched_at = pd.Timestamp.now(tz="UTC").tz_localize(None)
        frame = pd.DataFrame({"publication_number": sorted(numbers)})
        con.execute("BEGIN TRANSACTION")
        con.execute("DELETE FROM fulltext_matches WHERE query_hash = ? "
                    "AND window_start = ?", [qhash, w_start])
        con.execute("DELETE FROM fulltext_windows WHERE query_hash = ? "
                    "AND window_start = ?", [qhash, w_start])
        con.register("ft_frame", frame)
        con.execute("INSERT INTO fulltext_matches SELECT ?, publication_number, "
                    "?, ? FROM ft_frame", [qhash, w_start, fetched_at])
        con.unregister("ft_frame")
        complete = total == len(numbers)
        con.execute("INSERT INTO fulltext_windows VALUES (?,?,?,?,?,?,?,?)",
                    [qhash, query, w_start, w_end, total, len(numbers),
                     complete, fetched_at])
        con.execute("COMMIT")
        report.append((w_start, total, len(numbers), complete))
        print(f"  full-text {w_start:%Y-%m}: api {total}, collected "
              f"{len(numbers)}{'' if complete else '  <-- CHECK'}")
        sleep(1)
    return report


# --------------------------------------------------
# Classification
# --------------------------------------------------

def prefix_condition(prefixes):
    return " OR ".join(f"starts_with(cpv_code, '{p}')" for p in prefixes)


def run_classification(con, query=FULLTEXT_QUERY):
    for statement in SCHEMA:
        con.execute(statement)

    # Buyer names are checked in Python (regex with accent removal),
    # once per distinct name rather than once per notice.
    names = con.execute(
        "SELECT DISTINCT unnest(buyer_names) AS name FROM notices").df()
    names["is_defence"] = names["name"].map(is_defence_buyer)
    names["is_security_force"] = names["name"].map(
        is_military_status_security_force)
    con.register("buyer_flags",
                 names[names.is_defence | names.is_security_force])

    con.execute(f"""
    CREATE OR REPLACE TABLE notice_defence AS
    WITH mil AS (
        SELECT publication_number, list(cpv_code ORDER BY cpv_code) AS codes
        FROM notice_cpv WHERE {prefix_condition(MILITARY_CPV_PREFIXES)}
        GROUP BY 1),
    sec AS (
        SELECT publication_number, list(cpv_code ORDER BY cpv_code) AS codes
        FROM notice_cpv WHERE {prefix_condition(SECURITY_CPV_PREFIXES)}
        GROUP BY 1),
    buyer AS (
        SELECT n.publication_number,
               bool_or(b.is_defence) AS defence_buyer,
               bool_or(b.is_security_force) AS security_force_buyer
        FROM (SELECT publication_number, unnest(buyer_names) AS name
              FROM notices) n
        JOIN buyer_flags b USING (name)
        GROUP BY 1),
    ft AS (
        SELECT DISTINCT publication_number FROM fulltext_matches
        WHERE query_hash = '{query_hash(query)}'),
    evidence AS (
        SELECT n.publication_number,
               mil.codes AS military_cpv_codes,
               sec.codes AS security_cpv_codes,
               coalesce(buyer.defence_buyer, false) AS defence_buyer,
               coalesce(buyer.security_force_buyer, false)
                   AS security_force_buyer,
               list_contains(n.legal_bases, '{DEFENCE_DIRECTIVE}')
                   AS defence_directive,
               ft.publication_number IS NOT NULL AS fulltext_match
        FROM notices n
        LEFT JOIN mil USING (publication_number)
        LEFT JOIN sec USING (publication_number)
        LEFT JOIN buyer USING (publication_number)
        LEFT JOIN ft USING (publication_number))
    SELECT *,
        CASE WHEN military_cpv_codes IS NOT NULL THEN '1_military'
             WHEN defence_buyer OR defence_directive THEN '2_defence_related'
             WHEN security_cpv_codes IS NOT NULL OR security_force_buyer
                 THEN '3_security_dual_use'
             WHEN fulltext_match THEN '4_mentions_defence'
             ELSE 'none' END AS category,
        '{RULES_VERSION}' AS rules_version
    FROM evidence
    """)
    con.unregister("buyer_flags")

    counts = con.execute(
        "SELECT category, count(*) FROM notice_defence GROUP BY 1 ORDER BY 1"
    ).fetchall()
    windows = con.execute(
        "SELECT count(*), count(*) FILTER (WHERE NOT complete) "
        "FROM fulltext_windows WHERE query_hash = ?", [query_hash(query)]
    ).fetchone()
    return counts, windows
