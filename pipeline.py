"""Online Retail pipeline.

Steps: obtain the source xlsx -> rebuild a Parquet copy -> load raw into DuckDB ->
run staging.sql -> run metrics_definitions.sql -> run and report data quality checks
(chk_results from staging, chk_metrics from the metrics layer). Exits non-zero if any 'fail'
check has violations (a NULL violation count counts as a failure).

Usage:
    python pipeline.py                      # download from UCI, extract, build everything
    python pipeline.py --source FILE.xlsx   # use a local xlsx; skips download and extraction
    python pipeline.py --out-dir DIR        # write the Parquet copy and the DuckDB file to DIR
                                            # (default: data/); used by the tests
"""
import argparse
import hashlib
import shutil
import ssl
import urllib.request
import zipfile
from pathlib import Path

import certifi
import duckdb
import pandas as pd

UCI_URL = "https://archive.ics.uci.edu/static/public/352/online+retail.zip"
DOWNLOAD_TIMEOUT_S = 120  # per socket operation, not total: a stalled connection raises

ROOT = Path(__file__).resolve().parent
RAW_DIR = ROOT / "data" / "raw"      # untrusted download lives here, nothing else
DEFAULT_OUT_DIR = ROOT / "data"
ZIP_PATH = RAW_DIR / "online_retail.zip"
XLSX_PATH = RAW_DIR / "online_retail.xlsx"
STAGING_SQL = ROOT / "staging.sql"
METRICS_SQL = ROOT / "metrics_definitions.sql"


# ---------------------------------------------------------------- obtain the source file
def download_zip() -> None:
    """Download the zip unless it is already present."""
    if ZIP_PATH.exists():
        print(f"Using existing {ZIP_PATH.relative_to(ROOT)}")
        return
    print(f"Downloading {UCI_URL}")
    # certifi's CA bundle: python.org builds on macOS ship without root certs,
    # and we don't want to turn certificate verification off.
    ctx = ssl.create_default_context(cafile=certifi.where())
    part = ZIP_PATH.with_name(ZIP_PATH.name + ".part")
    with urllib.request.urlopen(UCI_URL, context=ctx, timeout=DOWNLOAD_TIMEOUT_S) as resp:
        with open(part, "wb") as f:       # "wb" truncates, so a leftover .part is overwritten
            shutil.copyfileobj(resp, f)
    part.replace(ZIP_PATH)  # only a complete download ever gets the final name


def extract_xlsx() -> Path:
    """Always re-extract from the zip, so the xlsx can never disagree with it."""
    with zipfile.ZipFile(ZIP_PATH) as zf:
        members = [n for n in zf.namelist() if n.lower().endswith(".xlsx")]
        if len(members) != 1:
            raise SystemExit(f"Expected exactly one .xlsx in the zip, found {zf.namelist()}")
        # Fixed output path, not zf.extract(): archive member names can never choose
        # where the file lands. Written to .part first, then renamed, like the download.
        part = XLSX_PATH.with_name(XLSX_PATH.name + ".part")
        part.write_bytes(zf.read(members[0]))
        part.replace(XLSX_PATH)
    return XLSX_PATH


def sha256_of(path: Path) -> str:
    """Fingerprint of the exact input file. UCI publishes no checksum to compare
    against; this proves that two runs used the identical file."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve_source(source_arg: str | None) -> Path:
    if source_arg:
        src = Path(source_arg).expanduser().resolve()
        if not src.is_file() or src.suffix.lower() != ".xlsx":
            raise SystemExit(f"--source must be an existing .xlsx file, got: {source_arg}")
        print(f"Using local source {src} (download and extraction skipped)")
        return src
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    download_zip()
    return extract_xlsx()


# ---------------------------------------------------------------- parquet copy
def rebuild_parquet(src: Path, parquet_path: Path) -> int:
    """Read the whole spreadsheet (~10 s), tag each row with its position, write Parquet.
    Rebuilt on every run: it is a typed, fast-to-read copy, not a skip-if-present cache.
    Returns the number of rows read from the file (the audit's source_rows)."""
    # All text columns are read as strings. InvoiceNo/StockCode so C/A prefixes and
    # letter suffixes (e.g. 'C536379', '85123A') are not mangled; CustomerID because
    # Excel stores ids as numbers (step 0b confirmed they load as clean 5-digit strings);
    # Description because the source mixes in a stray numeric value (1 row), which
    # Parquet rejects in a text column. Quantity/UnitPrice/InvoiceDate keep native types.
    text_cols = ["InvoiceNo", "StockCode", "Description", "CustomerID", "Country"]
    df = pd.read_excel(src, dtype={c: str for c in text_cols})
    # Zero-based dataframe position, assigned once before any filtering.
    # Spreadsheet row = source_row + 2 (header row, 1-based rows).
    df.insert(0, "source_row", range(len(df)))
    parquet_path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(parquet_path, index=False)
    return len(df)


# ---------------------------------------------------------------- database
def build_database(db_path: Path, parquet_path: Path, source_name: str,
                   source_rows: int, source_sha256: str) -> duckdb.DuckDBPyConnection:
    """Rebuild the DuckDB file from scratch: raw load, load_audit, then staging.sql.
    load_audit is CREATE OR REPLACE, so it always holds exactly this run's single row."""
    for leftover in (db_path, Path(str(db_path) + ".wal")):
        leftover.unlink(missing_ok=True)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(db_path))
    con.execute("CREATE OR REPLACE TABLE raw_retail AS SELECT * FROM read_parquet(?)",
                [str(parquet_path)])
    con.execute(
        """CREATE OR REPLACE TABLE load_audit AS
           SELECT CAST(? AS VARCHAR) AS source_file, CAST(? AS BIGINT) AS source_rows,
                  CAST(? AS VARCHAR) AS source_sha256, CAST(now() AS TIMESTAMP) AS loaded_at""",
        [source_name, source_rows, source_sha256])
    con.execute(STAGING_SQL.read_text())
    con.execute(METRICS_SQL.read_text())   # grain views, KPI macros, kpi_* views, chk_metrics
    return con


# ---------------------------------------------------------------- checks
def evaluate_checks(rows: list[tuple]) -> list[tuple]:
    """Return the rows that must fail the run. A 'fail' check fails when its violation
    count is > 0 or NULL (a NULL must never read as a pass); an unknown severity also
    fails, so a typo in staging.sql cannot disable a check."""
    failed = []
    for name, severity, violations in rows:
        if severity not in ("fail", "warn"):
            failed.append((name, severity, violations))
        elif severity == "fail" and (violations is None or violations > 0):
            failed.append((name, severity, violations))
    return failed


def report_and_check(con: duckdb.DuckDBPyConnection) -> list[tuple]:
    rows = con.execute(
        """SELECT check_name, severity, violations FROM chk_results
           UNION ALL
           SELECT check_name, severity, violations FROM chk_metrics""").fetchall()
    failed = set(evaluate_checks(rows))
    print("\n=== data quality checks (every warn count is quoted in the README) ===")
    for name, severity, violations in rows:
        status = "FAILED" if (name, severity, violations) in failed else "ok"
        shown = "NULL" if violations is None else f"{violations:,}"
        print(f"  [{severity:4}] {name:46} {shown:>10}  {status}")
    return list(failed)


def print_summaries(con: duckdb.DuckDBPyConnection) -> None:
    pd.set_option("display.width", 200)
    for title, sql in [
        ("summary_line_types", "SELECT * FROM summary_line_types"),
        ("summary_duplicate_sensitivity", "SELECT * FROM summary_duplicate_sensitivity"),
        ("load_audit", "SELECT * FROM load_audit"),
    ]:
        print(f"\n=== {title} ===")
        print(con.execute(sql).df().to_string(index=False))


# ---------------------------------------------------------------- main
def main() -> None:
    parser = argparse.ArgumentParser(description="Online Retail pipeline.")
    parser.add_argument("--source", help="path to a local xlsx; skips download and extraction")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR),
                        help="where the Parquet copy and retail.duckdb are written (default: data/)")
    args = parser.parse_args()
    out_dir = Path(args.out_dir).expanduser().resolve()
    parquet_path = out_dir / "cache" / "online_retail.parquet"
    db_path = out_dir / "retail.duckdb"

    src = resolve_source(args.source)
    sha = sha256_of(src)
    print(f"Source: {src}\nSHA-256: {sha}")
    source_rows = rebuild_parquet(src, parquet_path)
    print(f"Read {source_rows:,} rows from the file; wrote {parquet_path}")

    con = build_database(db_path, parquet_path, src.name, source_rows, sha)
    print(f"Built {db_path}")
    failed = report_and_check(con)
    print_summaries(con)
    con.close()
    if failed:
        raise SystemExit(f"\nData quality checks FAILED: {failed}")
    print("\nAll fail-level checks passed.")


if __name__ == "__main__":
    main()
