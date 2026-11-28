"""
Raw layer: one compressed JSON Lines file per collection window, laid out as

    data/raw/<source>/year=YYYY/month=MM/<label>.jsonl.gz

Each line holds one notice exactly as the API returned it, wrapped with
metadata (source, window, fields version, fetched-at). Raw files are never
edited by later steps: clean tables are rebuilt from them.
"""

import glob
import gzip
import json
import os
from datetime import date, datetime

from src import manifest


def _to_date(yyyymmdd):
    return date(int(yyyymmdd[:4]), int(yyyymmdd[4:6]), int(yyyymmdd[6:8]))


def convert_checkpoint(path, raw_root, source, fields_version, con, force=False):
    with open(path, "r", encoding="utf-8") as f:
        state = json.load(f)

    label = state["label"]
    year, month = label[:4], label[5:7]

    out_dir = os.path.join(raw_root, source, f"year={year}", f"month={month}")
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, f"{label}.jsonl.gz")

    up_to_date = (
        os.path.exists(out_path)
        and os.path.getmtime(out_path) >= os.path.getmtime(path)
    )

    if up_to_date and not force:
        action = "skipped"
    else:
        fetched_at = datetime.fromtimestamp(os.path.getmtime(path)).isoformat(
            timespec="seconds")
        tmp_path = out_path + ".tmp"
        with gzip.open(tmp_path, "wt", encoding="utf-8") as out:
            for notice in state["notices"].values():
                out.write(json.dumps({
                    "_source": source,
                    "_window": label,
                    "_fields_version": fields_version,
                    "_fetched_at": fetched_at,
                    "notice": notice,
                }, ensure_ascii=False) + "\n")
        os.replace(tmp_path, out_path)
        action = "written"

    manifest.upsert_window(
        con, source, label,
        _to_date(state["start"]), _to_date(state["end"]),
        state["total"], len(state["notices"]), bool(state["complete"]),
        fields_version, os.path.relpath(out_path),
    )
    return label, len(state["notices"]), action


def convert_all(checkpoint_dir, raw_root, source, fields_version, con, force=False):
    results = []
    for path in sorted(glob.glob(os.path.join(checkpoint_dir, "*.json"))):
        results.append(
            convert_checkpoint(path, raw_root, source, fields_version, con, force)
        )
    return results
