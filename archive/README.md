# Archive

Earlier, experimental versions of the project, kept for reference. They are
**not** part of the current pipeline and are not maintained. They expect to
be run from the project root (paths such as `checkpoints_v3/` are relative).

| File | What it was |
|---|---|
| `main.py` | First collector: one long `FT=defence` query straight to CSV. Stopped early (21,692 of 27,131 notices). |
| `version2.py` | Monthly windows with JSON checkpoints and reconciliation; writes `checkpoints/`. |
| `ted_collector.py` | Improved monthly collector (24 fields); writes `checkpoints_v3/`. |
| `builddatabase.py` | Built `tender_data.duckdb` / `notices.parquet` from the checkpoints; first defence rules (buyer patterns reused in `src/classify.py`). |
| `dashboard.py` | First Streamlit dashboard, reading `notices.parquet`. Replaced by `app.py`. |
| `check.py`, `cpv_inspect.py`, `dryrun.py`, `cheapcheck.py` | One-off inspection scripts. |
| `tender_pipeline_scaffold/` | Unused scaffold. |
