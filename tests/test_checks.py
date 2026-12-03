"""Acceptance tests for pipeline.py's data quality gate (Step 1-2).

Each test breaks something on purpose and asserts the run would fail (or, for warn
rows, would not). Run after `python pipeline.py` has built data/retail.duckdb:

    python tests/test_checks.py        # plain runner, no extra dependencies
    pytest tests/test_checks.py        # also works under pytest

Tests that modify data work on a temporary COPY of the database, never the real one.
"""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import duckdb
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import pipeline  # noqa: E402

BASE_DB = ROOT / "data" / "retail.duckdb"
PARQUET = ROOT / "data" / "cache" / "online_retail.parquet"


def copy_of_db(tmp: Path) -> duckdb.DuckDBPyConnection:
    target = tmp / "copy.duckdb"
    shutil.copy(BASE_DB, target)
    return duckdb.connect(str(target))


def failing_checks(con) -> set[str]:
    rows = con.execute("SELECT check_name, severity, violations FROM chk_results").fetchall()
    return {name for name, _, _ in pipeline.evaluate_checks(rows)}


def rerun_staging(con) -> None:
    con.execute(pipeline.STAGING_SQL.read_text())


# ---------------------------------------------------------------- the gate itself
def test_null_violation_count_fails():
    assert pipeline.evaluate_checks([("x", "fail", None)]) == [("x", "fail", None)]


def test_zero_fail_and_any_warn_pass():
    assert pipeline.evaluate_checks([("a", "fail", 0), ("b", "warn", 5), ("c", "warn", None)]) == []


def test_unknown_severity_fails():
    assert pipeline.evaluate_checks([("x", "FAIL", 0)]) == [("x", "FAIL", 0)]


# ---------------------------------------------------------------- the real database
def test_baseline_passes_and_warns_do_not_fail():
    with tempfile.TemporaryDirectory() as d:
        con = copy_of_db(Path(d))
        rows = dict((n, v) for n, _, v in con.execute(
            "SELECT check_name, severity, violations FROM chk_results").fetchall())
        assert failing_checks(con) == set()
        # warn rows with non-zero counts exist and still do not fail the run
        assert rows["invoice_spans_multiple_timestamps"] == 43
        assert rows["customer_in_multiple_countries"] == 8


def test_empty_raw_table_fails():
    with tempfile.TemporaryDirectory() as d:
        con = copy_of_db(Path(d))
        con.execute("DELETE FROM raw_retail")
        assert "raw_retail_nonempty" in failing_checks(con)


def test_truncated_raw_table_fails():
    with tempfile.TemporaryDirectory() as d:
        con = copy_of_db(Path(d))
        con.execute("DELETE FROM raw_retail WHERE source_row < 100")
        assert "source_to_raw_row_count" in failing_checks(con)


def test_load_audit_empty_or_duplicated_fails():
    with tempfile.TemporaryDirectory() as d:
        con = copy_of_db(Path(d))
        con.execute("INSERT INTO load_audit SELECT * FROM load_audit")   # a run that appended
        assert "load_audit_has_one_row" in failing_checks(con)
        con.execute("DELETE FROM load_audit")
        assert "load_audit_has_one_row" in failing_checks(con)


def test_null_in_load_audit_counts_as_violation_not_pass():
    """Two independent layers: the SQL COALESCE turns the NULL into 1, and (separately,
    see test_null_violation_count_fails) pipeline.py fails any NULL anyway."""
    with tempfile.TemporaryDirectory() as d:
        con = copy_of_db(Path(d))
        con.execute("UPDATE load_audit SET source_rows = NULL")
        violations = con.execute(
            "SELECT violations FROM chk_results WHERE check_name = 'source_to_raw_row_count'"
        ).fetchone()[0]
        assert violations == 1, f"SQL layer let a NULL through: {violations!r}"
        assert "source_to_raw_row_count" in failing_checks(con)


def test_unclassifiable_line_fails():
    with tempfile.TemporaryDirectory() as d:
        con = copy_of_db(Path(d))
        con.execute("UPDATE raw_retail SET UnitPrice = -5 WHERE source_row = 0")
        rerun_staging(con)
        assert "unclassified_lines" in failing_checks(con)


def test_shifted_rows_make_the_override_fail_instead_of_retargeting():
    """Simulates a changed input file: row positions shift, so the override's composite
    key no longer matches. It must fail loudly, not silently do nothing."""
    with tempfile.TemporaryDirectory() as d:
        con = copy_of_db(Path(d))
        con.execute("UPDATE raw_retail SET source_row = source_row + 1 WHERE source_row >= 222000")
        rerun_staging(con)
        failed = failing_checks(con)
        assert "reversal_override_matches_exactly_one_line" in failed
        assert "override_flag_count_matches_table" in failed


def test_override_changes_effective_code_but_never_the_raw_code():
    with tempfile.TemporaryDirectory() as d:
        con = copy_of_db(Path(d))
        raw_code, eff_code, is_override, is_non_product, line_type = con.execute(
            """SELECT stock_code, effective_stock_code, is_override, is_non_product, line_type
               FROM stg_transactions WHERE source_row = 222681""").fetchone()
        assert (raw_code, eff_code, is_override) == ("M", "22502", True)
        assert is_non_product is False and line_type == "cancellation"
        assert con.execute("SELECT COUNT(*) FROM stg_transactions WHERE is_override").fetchone()[0] == 1


# ---------------------------------------------------------------- load_audit and exit code
def test_load_audit_is_replaced_not_appended():
    with tempfile.TemporaryDirectory() as d:
        db = Path(d) / "twice.duckdb"
        for _ in range(2):
            con = pipeline.build_database(db, PARQUET, "t.xlsx", 541909, "abc")
            con.close()
        con = duckdb.connect(str(db))
        assert con.execute("SELECT COUNT(*) FROM load_audit").fetchone()[0] == 1
        assert failing_checks(con) == set()


def build_from_truncated_file(tmp: Path, n_rows: int, override_table_emptied: bool):
    """Build a database from only the first n_rows of the dataset, as a cut-off file
    would load: the file count and the table count AGREE, so source_to_raw cannot notice.
    Optionally empty ref_reversal_overrides too, so the override check cannot notice either."""
    parquet = tmp / "truncated.parquet"
    pd.read_parquet(PARQUET).head(n_rows).to_parquet(parquet, index=False)
    sql = pipeline.STAGING_SQL.read_text()
    if override_table_emptied:
        marker = "effective_stock_code, evidence);"
        assert sql.count(marker) == 1
        sql = sql.replace(marker, "effective_stock_code, evidence) WHERE FALSE;")
    patched = tmp / "staging_patched.sql"
    patched.write_text(sql)
    original = pipeline.STAGING_SQL
    pipeline.STAGING_SQL = patched
    try:
        return pipeline.build_database(tmp / "trunc.duckdb", parquet, "truncated.xlsx", n_rows, "abc")
    finally:
        pipeline.STAGING_SQL = original


def test_truncated_file_is_caught_by_the_row_count_guard_alone():
    """The truncation guard must work for its own reason. Cut the file at 300,000 rows
    (the override row 222681 is still present, so the override check passes), and again
    at 2,000 rows with the override table emptied (nothing for the override check to
    check). In both cases the ONLY failing check must be source_vs_documented_row_count."""
    for n_rows, emptied in [(300_000, False), (2_000, True)]:
        with tempfile.TemporaryDirectory() as d:
            con = build_from_truncated_file(Path(d), n_rows, emptied)
            assert failing_checks(con) == {"source_vs_documented_row_count"}, (
                n_rows, emptied, failing_checks(con))


def test_pipeline_exits_nonzero_on_a_truncated_input_file():
    """End to end: a slice of the file must exit non-zero, and the row-count guard must
    be among the checks reported as FAILED (not only the override check, which fails
    incidentally here because the slice does not contain row 222681)."""
    with tempfile.TemporaryDirectory() as d:
        tiny = Path(d) / "tiny.xlsx"
        pd.read_parquet(PARQUET).drop(columns=["source_row"]).head(2000).to_excel(tiny, index=False)
        proc = subprocess.run(
            [sys.executable, str(ROOT / "pipeline.py"), "--source", str(tiny),
             "--out-dir", str(Path(d) / "out")],
            capture_output=True, text=True)
        assert proc.returncode != 0, proc.stdout[-500:]
        failed_lines = [ln for ln in proc.stdout.splitlines() if ln.rstrip().endswith("FAILED")]
        assert any("source_vs_documented_row_count" in ln for ln in failed_lines), failed_lines


if __name__ == "__main__":
    if not BASE_DB.exists():
        sys.exit("data/retail.duckdb not found: run `python pipeline.py` first")
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS  {name}")
        except Exception as exc:  # report every failure, not just the first
            failed += 1
            print(f"FAIL  {name}: {type(exc).__name__}: {exc}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
