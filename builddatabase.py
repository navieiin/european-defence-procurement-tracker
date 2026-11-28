"""
Builds the analysis database from the JSON checkpoints.

Reads  : checkpoints_v3/*.json   (raw notices, never modified here)
Writes : tender_data.duckdb      (table: notices)
         notices.parquet         (same data, for sharing or dashboards)

Safe to re-run at any time. Changing the classification rules below does
not require downloading anything again.
"""

import glob
import json
import re
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime

import duckdb
import pandas as pd
import pycountry

CHECKPOINT_DIR = "checkpoints_v3"
CPV_FILE = "cpv_2008_xml/cpv_2008.xml"
DB_FILE = "tender_data.duckdb"
PARQUET_FILE = "notices.parquet"

RULES_VERSION = "v3"

# --------------------------------------------------
# Classification rules (first pass, edit as you validate)
# --------------------------------------------------

MILITARY_CPV_PREFIXES = (
    "353", "354", "355", "356", "357", "358",  # military equipment
    "75220",                                    # defence services
    "5063",                                     # repair of military vehicles
)

MILITARY_DESCRIPTION_WORDS = re.compile(
    r"military|weapon|ammunition|warship|defence materials",
    re.IGNORECASE,
)

# Matched against the buyer name AFTER accents are removed
# (Défense -> Defense, Försvar -> Forsvar, Exército -> Exercito).
# First pass, built from the buyers that were missed in the v1 rules:
# Czech/Slovak/Croatian/Polish/Slovene "obran/obron/obramb", Dutch
# "Defensie", French "Défense", Estonian "Kaitse...", Latvian, Lithuanian,
# Portuguese "Estado Maior", Polish "Regionalna Baza Logistyczna" and
# "Sił Zbrojnych", Swedish FMV, Bundeswehr IT (BWI GmbH).
DEFENCE_BUYER_PATTERN = re.compile(
    r"defen[cs]|defes[ao]|difesa|verteidigung|forsvar|puolustus|"
    r"obran|obron|obramb|"
    r"armed forces|\barmy\b|\bnavy\b|air force|bundeswehr|bwi gmbh|\bfmv\b|"
    r"zbrojn|wojsk|wojenn|baza logistyczna|baza lotnictwa|milit|"
    r"armee|[ej]ercito|exercito|armada|marinha|estado[ -]?maior|forca aerea|"
    r"kaitse(invest|minist|vae|liit|ressurs)|"
    r"aizsardzibas (minist|logist|spek)|gynybos (resurs|minist)|kariuomen|"
    r"aparar|honved|\bnato\b|"
    # added in v3, from buyers still unclear after v2:
    r"armasuisse|minarm|\bsid (nord|sud|est|ouest|atlantique)|"
    r"mando de apoyo|jefatura de (asuntos|la seccion|apoyo)|base aerea|"
    r"intendente de|\binta\b|"
    r"bw bekleidung|bwfuhrpark|\bbwi\b|\bum \d{4,5}\b|"
    r"отбран|воен|αμυν",
    re.IGNORECASE,
)

# Names that contain a defence word but are not military buyers.
NOT_DEFENCE_BUYER_PATTERN = re.compile(
    r"civil defen[cs]e|civil protection|protection civile|proteccion civil|"
    r"protezione civile|zivilschutz|flood defen[cs]e|sea defen[cs]e|"
    r"coastal defen[cs]e|consumer defen[cs]e|defensor del pueblo",
    re.IGNORECASE,
)


def strip_accents(text):
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c))

CIVIL_SECURITY_PREFIXES = ("35", "797")

# Directive 2009/81/EC (defence and security procurement). Stored as a flag
# for validation; it is NOT yet used to decide the category.
DEFENCE_DIRECTIVE_CODE = "32009L0081"


# --------------------------------------------------
# Helpers
# --------------------------------------------------

def as_list(value):
    if value is None or value == "":
        return []
    return value if isinstance(value, list) else [value]


def to_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def sum_numeric(value):
    numbers = [to_float(v) for v in as_list(value)]
    numbers = [n for n in numbers if n is not None]
    return sum(numbers) if numbers else None


def join_unique(value, separator="; "):
    return separator.join(dict.fromkeys(str(v) for v in as_list(value)))


def multilingual(value, separator="; "):
    """Pick English if present, else the first language available."""
    if isinstance(value, dict):
        picked = value.get("eng") or next(iter(value.values()), None)
        return join_unique(picked, separator)
    return join_unique(value, separator)


def load_cpv(path):
    cpv = {}
    root = ET.parse(path).getroot()
    for element in root.findall(".//CPV"):
        code = element.get("CODE")
        for text_element in element.findall("TEXT"):
            if text_element.get("LANG") == "EN":
                cpv[code.split("-")[0]] = text_element.text.strip()
    return cpv


def country_names(value):
    names = []
    for code in dict.fromkeys(as_list(value) or ["Unknown"]):
        info = pycountry.countries.get(alpha_3=code)
        names.append(info.name if info else code)
    return " | ".join(names)


# --------------------------------------------------
# 1. Load every checkpoint (month and day files), de-duplicated
# --------------------------------------------------

notices = {}
files = sorted(glob.glob(f"{CHECKPOINT_DIR}/*.json"))
print("Checkpoint files:", len(files))

for path in files:
    with open(path, "r", encoding="utf-8") as f:
        state = json.load(f)
    notices.update(state["notices"])

print("Unique notices loaded:", len(notices))

cpv_dictionary = load_cpv(CPV_FILE)


# --------------------------------------------------
# 2. Flatten notices into rows
# --------------------------------------------------

rows = []

for notice in notices.values():

    cpv_codes = list(dict.fromkeys(as_list(notice.get("classification-cpv"))))
    descriptions = [
        cpv_dictionary.get(code.split("-")[0], "Description unavailable")
        for code in cpv_codes
    ]

    buyer = multilingual(notice.get("buyer-name"), ", ") or "Unknown buyer"
    legal_basis = join_unique(notice.get("legal-basis"))

    military_cpv = (
        any(code.startswith(MILITARY_CPV_PREFIXES) for code in cpv_codes)
        or any(MILITARY_DESCRIPTION_WORDS.search(d) for d in descriptions)
    )
    buyer_ascii = strip_accents(buyer)
    defence_buyer = bool(DEFENCE_BUYER_PATTERN.search(buyer_ascii)) \
        and not NOT_DEFENCE_BUYER_PATTERN.search(buyer_ascii)
    civil_security = any(code.startswith(CIVIL_SECURITY_PREFIXES) for code in cpv_codes)

    if military_cpv:
        category = "1_core_defence_cpv"
    elif defence_buyer:
        category = "2_defence_buyer_other"
    elif DEFENCE_DIRECTIVE_CODE in legal_basis:
        category = "3_defence_directive_other_buyer"
    elif civil_security:
        category = "4_civil_security_cpv"
    else:
        category = "5_unclear_review_needed"

    rows.append({
        "publication_number": notice.get("publication-number"),
        "publication_date": (notice.get("publication-date") or "")[:10],
        "notice_title": multilingual(notice.get("notice-title")) or "Title unavailable",
        "buyer": buyer,
        "country": country_names(notice.get("buyer-country")),
        "buyer_legal_type": join_unique(notice.get("buyer-legal-type")),
        "notice_type": notice.get("notice-type"),
        "form_type": notice.get("form-type"),
        "contract_nature": join_unique(notice.get("contract-nature")),
        "procedure_type": notice.get("procedure-type"),
        "legal_basis": legal_basis,
        "place_of_performance": join_unique(notice.get("place-of-performance")),
        "total_value": to_float(notice.get("total-value")),
        "total_value_currency": join_unique(notice.get("total-value-cur")),
        "estimated_value_proc": to_float(notice.get("estimated-value-proc")),
        "estimated_value_proc_currency": join_unique(notice.get("estimated-value-cur-proc")),
        "estimated_value_lots": sum_numeric(notice.get("estimated-value-lot")),
        "estimated_value_lots_currency": join_unique(notice.get("estimated-value-cur-lot")),
        "result_value_lots": sum_numeric(notice.get("result-value-lot")),
        "result_value_lots_currency": join_unique(notice.get("result-value-cur-lot")),
        "winners": multilingual(notice.get("winner-name")),
        "winner_selection_status": join_unique(notice.get("winner-selection-status")),
        "tender_deadline": join_unique(notice.get("deadline-receipt-tender-date-lot")),
        "cpv_codes": ", ".join(cpv_codes),
        "cpv_descriptions": "; ".join(descriptions),
        "military_cpv": military_cpv,
        "defence_buyer": defence_buyer,
        "civil_security_cpv": civil_security,
        "defence_directive": DEFENCE_DIRECTIVE_CODE in legal_basis,
        "category": category,
        "in_scope": category in ("1_core_defence_cpv", "2_defence_buyer_other"),
        "rules_version": RULES_VERSION,
        "built_at": datetime.now().isoformat(timespec="seconds"),
    })

df = pd.DataFrame(rows)
df["publication_date"] = pd.to_datetime(df["publication_date"], errors="coerce")
df["year"] = df["publication_date"].dt.year
df["month"] = df["publication_date"].dt.strftime("%Y-%m")


# --------------------------------------------------
# 3. Write DuckDB and Parquet
# --------------------------------------------------

con = duckdb.connect(DB_FILE)
con.execute("CREATE OR REPLACE TABLE notices AS SELECT * FROM df")
con.close()

df.to_parquet(PARQUET_FILE, index=False)

print(f"\nSaved {len(df)} notices to {DB_FILE} and {PARQUET_FILE}")


# --------------------------------------------------
# 4. Summary
# --------------------------------------------------

print("\nCategory counts by year:")
print(pd.crosstab(df["year"], df["category"]))

print("\nShare of notices with a value, by year:")
summary = df.groupby("year").agg(
    notices=("publication_number", "count"),
    with_total_value=("total_value", lambda s: round(s.notna().mean() * 100, 1)),
    with_winner=("winners", lambda s: round((s != "").mean() * 100, 1)),
    defence_directive=("defence_directive", "sum"),
)
print(summary)

print("\nCurrencies on total_value:")
print(df["total_value_currency"].value_counts().head(8))