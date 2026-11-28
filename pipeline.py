"""
Pipeline entry point.

    python pipeline.py init       create folders and the manifest
    python pipeline.py to-raw     convert checkpoints_v3 into the raw layer
    python pipeline.py status     show every window and whether it reconciles

    python pipeline.py ingest-backfill --start 2026-11-01 --end 2026-11-27
                                  collect every day in the range that is not
                                  yet complete (--force re-collects them all)
    python pipeline.py ingest-update
                                  collect the last few days plus any missing
                                  days since the last complete one
    python pipeline.py ingest-status
                                  recent runs and days that are not complete
    python pipeline.py classify   defence research filter (table notice_defence)
    python pipeline.py transform  rebuild notices, notice_cpv and
                                  cpv_reference from the raw notices

Run from the project folder (the one that contains checkpoints_v3).
"""

import argparse
import os
from datetime import date

from src import classify, db, ingest, manifest, raw, transform
from src.config import load_config, project_path
from src.ted_api import TedClient


def run_ingest_command(args, config):
    settings = config["ingest"]
    location = db.database_location(config)
    print(f"Database: {location}")
    con = db.connect(location)
    ingest.create_schema(con)
    try:
        if args.command == "ingest-status":
            runs, open_days, done = ingest.status_report(con, settings)
            print(f"Scope '{settings['scope_name']}': {len(done)} complete day(s)"
                  + (f", {min(done)} to {max(done)}" if done else ""))
            print("\nRecent runs:")
            for row in runs:
                print("  " + " | ".join(str(v) for v in row))
            print(f"\nDays attempted but never complete: {len(open_days)}")
            for day, total, unique, statuses in open_days:
                print(f"  {day}: api {total}, unique {unique}, {statuses}")
            return

        today = date.today()
        done = ingest.complete_days(con, settings)
        if args.command == "ingest-backfill":
            if not args.start:
                raise SystemExit("ingest-backfill needs --start YYYY-MM-DD")
            start = date.fromisoformat(args.start)
            end = date.fromisoformat(args.end) if args.end else today
            days = ingest.backfill_days(start, min(end, today), done, args.force)
        else:
            try:
                days = ingest.update_days(today, settings["refresh_days"], done)
            except ValueError as error:
                raise SystemExit(str(error))

        if not days:
            print("Nothing to collect: every requested day is already complete.")
            return
        client = TedClient(max_retries=settings["max_retries"],
                           timeout=settings["timeout_seconds"])
        mode = args.command.replace("ingest-", "")
        ingest.run_ingest(client, con, settings, days, mode)
    finally:
        con.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=[
        "init", "to-raw", "status",
        "ingest-backfill", "ingest-update", "ingest-status", "transform",
        "classify"])
    parser.add_argument("--start", help="first day, YYYY-MM-DD (backfill)")
    parser.add_argument("--end", help="last day, YYYY-MM-DD (default: today)")
    parser.add_argument("--force", action="store_true",
                        help="to-raw: rewrite raw files even if up to date; "
                             "ingest-backfill: re-collect complete days")
    args = parser.parse_args()

    config = load_config()
    paths = {name: project_path(p) for name, p in config["paths"].items()}

    if args.command == "transform":
        location = db.database_location(config)
        print(f"Database: {location}")
        con = db.connect(location)
        try:
            results = transform.run_transform(
                con, project_path("cpv_2008_xml/cpv_2008.xml"))
        finally:
            con.close()
        for label, value in results.items():
            print(f"  {label:<48}{value:>12,}")
        return

    if args.command == "classify":
        location = db.database_location(config)
        print(f"Database: {location}")
        con = db.connect(location)
        try:
            lo, hi = con.execute("SELECT min(publication_date), "
                                 "max(publication_date) FROM notices").fetchone()
            settings = config["ingest"]
            client = TedClient(max_retries=settings["max_retries"],
                               timeout=settings["timeout_seconds"])
            print("Collecting TED full-text matches (only missing or recent "
                  "months)...")
            classify.collect_fulltext(client, con, lo, hi)
            counts, (months, incomplete) = classify.run_classification(con)
        finally:
            con.close()
        print(f"\nFull-text months: {months}, incomplete: {incomplete}")
        print(f"Rules version {classify.RULES_VERSION}:")
        for category, count in counts:
            print(f"  {category:<24}{count:>12,}")
        return

    if args.command.startswith("ingest-"):
        run_ingest_command(args, config)
        return

    if args.command == "init":
        for key in ("raw", "clean", "marts"):
            os.makedirs(paths[key], exist_ok=True)
        manifest.connect(paths["manifest"]).close()
        print("Folders and manifest ready.")
        return

    con = manifest.connect(paths["manifest"])

    if args.command == "to-raw":
        results = raw.convert_all(
            paths["checkpoints"], paths["raw"], "ted",
            config["sources"]["ted"]["fields_version"], con, args.force,
        )
        for label, count, action in results:
            print(f"{label}: {count} notices, {action}")
        print(f"\n{len(results)} checkpoint files processed.")

    if args.command in ("to-raw", "status"):
        rows = manifest.status_rows(con)
        print(f"\n{'window':<12}{'api_total':>10}{'collected':>11}"
              f"{'diff':>7}  complete  fields")
        problems = 0
        for label, _, _, total, collected, diff, complete, fields in rows:
            flag = "" if (diff == 0 and complete) else "  <-- CHECK"
            problems += bool(flag)
            print(f"{label:<12}{total:>10}{collected:>11}{diff:>7}  "
                  f"{str(complete):<9} {fields}{flag}")
        print(f"\nWindows needing attention: {problems}")

    con.close()


if __name__ == "__main__":
    main()
