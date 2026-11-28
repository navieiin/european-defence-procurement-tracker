"""
The manifest records every collection window that has been turned into the
raw layer: its date range, the API total, how many notices were collected,
and where the raw file lives. It answers "what do we have, and is it
complete?" without opening any data file.
"""

import os
from datetime import datetime

import duckdb

SCHEMA = """
CREATE TABLE IF NOT EXISTS windows (
    source         VARCHAR,
    label          VARCHAR,
    window_start   DATE,
    window_end     DATE,
    api_total      BIGINT,
    collected      BIGINT,
    complete       BOOLEAN,
    fields_version VARCHAR,
    raw_path       VARCHAR,
    updated_at     TIMESTAMP,
    PRIMARY KEY (source, label)
)
"""


def connect(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = duckdb.connect(path)
    con.execute(SCHEMA)
    return con


def upsert_window(con, source, label, window_start, window_end, api_total,
                  collected, complete, fields_version, raw_path):
    con.execute(
        "INSERT OR REPLACE INTO windows VALUES (?,?,?,?,?,?,?,?,?,?)",
        [source, label, window_start, window_end, api_total, collected,
         complete, fields_version, raw_path, datetime.now()],
    )


def status_rows(con):
    return con.execute(
        """
        SELECT label, window_start, window_end, api_total, collected,
               api_total - collected AS diff, complete, fields_version
        FROM windows ORDER BY window_start, label
        """
    ).fetchall()
