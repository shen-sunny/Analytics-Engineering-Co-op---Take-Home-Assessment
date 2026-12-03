"""Independent re-classification of every source row, compared with staging.

staging.sql assigns each row a line_type in SQL. This script reimplements the SAME rules in
pandas (a different engine and a different language) straight from the Parquet copy of the
raw file, then compares the result with stg_transactions row by row.

What this proves: the SQL implements the written rules correctly on all 541,909 rows.
What it does NOT prove: that the rules themselves are right. That evidence is the profiling
(profiling_output.txt) and the spot checks recorded in DECISION_LOG.md.

Run after `python pipeline.py`:
    python verification/classification_crosscheck.py
Exits non-zero on any mismatch. Output is also written to
verification/classification_crosscheck_output.txt.
"""
import sys
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
PARQUET = ROOT / "data" / "cache" / "online_retail.parquet"
DB = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "retail.duckdb"  # optional path
OUT = Path(__file__).with_name("classification_crosscheck_output.txt")

lines: list[str] = []


def say(text: str = "") -> None:
    print(text)
    lines.append(text)


df = pd.read_parquet(PARQUET)
invoice = df["InvoiceNo"].str.strip()
code = df["StockCode"].str.strip().str.upper()
qty, price = df["Quantity"], df["UnitPrice"]

# Same precedence as staging.sql: the first matching rule wins.
conditions = [
    invoice.str.startswith("A") | (code == "B"),   # bad_debt_adjustment
    invoice.str.startswith("C"),                   # cancellation
    (qty < 0) & (price > 0),                       # unmarked_return
    qty < 0,                                       # stock_adjustment
    price == 0,                                    # zero_price
    (qty > 0) & (price > 0),                       # sale
]
labels = ["bad_debt_adjustment", "cancellation", "unmarked_return",
          "stock_adjustment", "zero_price", "sale"]
df["pandas_line_type"] = np.select(conditions, labels, default="unclassified")

con = duckdb.connect(str(DB), read_only=True)
staged = con.execute("SELECT source_row, line_type FROM stg_transactions").df()
merged = df[["source_row", "pandas_line_type"]].merge(staged, on="source_row", how="outer",
                                                      indicator=True)

only_one_side = int((merged["_merge"] != "both").sum())
mismatches = int((merged["pandas_line_type"] != merged["line_type"]).sum())

say(f"rows compared: {len(merged):,}")
say(f"rows present on only one side: {only_one_side}")
say(f"classification mismatches: {mismatches}")
say()
say("line_type counts (pandas | staging):")
counts = pd.concat([merged["pandas_line_type"].value_counts().rename("pandas"),
                    merged["line_type"].value_counts().rename("staging")], axis=1).fillna(0)
say(counts.astype(int).to_string())

OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
sys.exit(1 if (only_one_side or mismatches) else 0)
