"""
Database connection. One DuckDB database holds the raw layer, the ingestion
log and (later) the clean tables.

Where the database lives:
  * default: the local file from config/pipeline.toml [database] path
  * override: environment variable PIPELINE_DB, e.g. "md:ted_pipeline"
    for MotherDuck. MotherDuck also needs MOTHERDUCK_TOKEN in the
    environment; never put the token in code or config files.
"""

import os

import duckdb

from src.config import project_path


def database_location(config):
    return os.environ.get("PIPELINE_DB") or project_path(config["database"]["path"])


def connect(location):
    if location.startswith("md:"):
        name = location[3:].split("?")[0]
        if not os.environ.get("MOTHERDUCK_TOKEN"):
            raise SystemExit("PIPELINE_DB points to MotherDuck but the "
                             "MOTHERDUCK_TOKEN environment variable is not set.")
        con = duckdb.connect("md:")
        if name:
            # Creates the MotherDuck database on first use
            con.execute(f'CREATE DATABASE IF NOT EXISTS "{name}"')
            con.execute(f'USE "{name}"')
        return con
    os.makedirs(os.path.dirname(os.path.abspath(location)), exist_ok=True)
    return duckdb.connect(location)
