"""
Pipeline entry point.

    python pipeline.py init       create folders and the manifest
    python pipeline.py to-raw     convert checkpoints_v3 into the raw layer
    python pipeline.py status     show every window and whether it reconciles

Run from the project folder (the one that contains checkpoints_v3).
"""

import argparse
import os

from src import manifest, raw
from src.config import load_config, project_path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["init", "to-raw", "status"])
    parser.add_argument("--force", action="store_true",
                        help="rewrite raw files even if up to date")
    args = parser.parse_args()

    config = load_config()
    paths = {name: project_path(p) for name, p in config["paths"].items()}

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
