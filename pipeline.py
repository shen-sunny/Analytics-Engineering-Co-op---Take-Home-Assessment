"""Online Retail pipeline.

STEP 0 ONLY (current state): obtain the source xlsx, then rebuild a Parquet copy.
Later steps add: raw load into DuckDB, staging.sql, data quality checks.

Usage:
    python pipeline.py                      # download from UCI, extract, rebuild Parquet
    python pipeline.py --source FILE.xlsx   # use a local xlsx; skips download and extraction
"""
import argparse
import hashlib
import shutil
import ssl
import urllib.request
import zipfile
from pathlib import Path

import certifi
import pandas as pd

UCI_URL = "https://archive.ics.uci.edu/static/public/352/online+retail.zip"
DOWNLOAD_TIMEOUT_S = 120  # per socket operation, not total: a stalled connection raises

ROOT = Path(__file__).resolve().parent
RAW_DIR = ROOT / "data" / "raw"      # untrusted download lives here, nothing else
CACHE_DIR = ROOT / "data" / "cache"
ZIP_PATH = RAW_DIR / "online_retail.zip"
XLSX_PATH = RAW_DIR / "online_retail.xlsx"
PARQUET_PATH = CACHE_DIR / "online_retail.parquet"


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


def rebuild_parquet(src: Path) -> pd.DataFrame:
    """Read the whole spreadsheet (~10 s), tag each row with its position, write Parquet.
    Rebuilt on every run: it is a typed, fast-to-read copy, not a skip-if-present cache."""
    # All text columns are read as strings. InvoiceNo/StockCode so C/A prefixes and
    # letter suffixes (e.g. 'C536379', '85123A') are not mangled; CustomerID to avoid
    # float ids (unverified until profiling); Description because the source mixes in
    # stray numeric values, which Parquet rejects in a text column.
    # Quantity/UnitPrice/InvoiceDate keep their native types.
    text_cols = ["InvoiceNo", "StockCode", "Description", "CustomerID", "Country"]
    df = pd.read_excel(src, dtype={c: str for c in text_cols})
    # Zero-based dataframe position, assigned once before any filtering.
    # Spreadsheet row = source_row + 2 (header row, 1-based rows).
    df.insert(0, "source_row", range(len(df)))
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    df.to_parquet(PARQUET_PATH, index=False)
    return df


def main() -> None:
    parser = argparse.ArgumentParser(description="Online Retail pipeline (step 0).")
    parser.add_argument("--source", help="path to a local xlsx; skips download and extraction")
    args = parser.parse_args()

    src = resolve_source(args.source)
    print(f"Source: {src}")
    print(f"SHA-256: {sha256_of(src)}")
    df = rebuild_parquet(src)
    print(f"Wrote {len(df):,} rows to {PARQUET_PATH.relative_to(ROOT)}")
    print(df.dtypes.to_string())


if __name__ == "__main__":
    main()
