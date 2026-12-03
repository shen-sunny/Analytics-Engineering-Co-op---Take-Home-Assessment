"""Mutation check for tests/test_checks.py: weaken one check at a time (in a temporary copy
of staging.sql, or by patching pipeline.py's NULL guard in memory) and confirm the matching
test goes red. A test that stays green under its mutation is vacuous.

    python tests/mutation_check.py      # needs data/retail.duckdb (run pipeline.py first)

Nothing in the repo is modified; mutated databases live in a temporary directory.
"""
import importlib.util
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import pipeline  # noqa: E402

spec = importlib.util.spec_from_file_location("test_checks", ROOT / "tests" / "test_checks.py")
tc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tc)

ORIGINAL_SQL = (ROOT / "staging.sql").read_text()
REAL_DB = tc.BASE_DB

# label: (text to find in staging.sql, replacement, tests that must go red)
SQL_MUTATIONS = {
    "drop COALESCE in source_to_raw (a NULL would read as pass in SQL)": (
        "COALESCE(ABS((SELECT MAX(source_rows) FROM load_audit)\n"
        "                  - (SELECT COUNT(*) FROM raw_retail)), 1)",
        "ABS((SELECT MAX(source_rows) FROM load_audit)\n"
        "                  - (SELECT COUNT(*) FROM raw_retail))",
        ["test_null_in_load_audit_counts_as_violation_not_pass"]),
    "downgrade the override check to warn": (
        "SELECT 'reversal_override_matches_exactly_one_line', 'fail', COUNT(*)",
        "SELECT 'reversal_override_matches_exactly_one_line', 'warn', COUNT(*)",
        ["test_shifted_rows_make_the_override_fail_instead_of_retargeting"]),
    "downgrade the non-empty check to warn": (
        "SELECT 'raw_retail_nonempty', 'fail',",
        "SELECT 'raw_retail_nonempty', 'warn',",
        ["test_empty_raw_table_fails"]),
    "downgrade the documented row-count guard to warn": (
        "SELECT 'source_vs_documented_row_count', 'fail',",
        "SELECT 'source_vs_documented_row_count', 'warn',",
        ["test_truncated_file_is_caught_by_the_row_count_guard_alone"]),
}
# NOT covered here: test_pipeline_exits_nonzero_on_a_truncated_input_file runs pipeline.py as a
# subprocess, which reads the real staging.sql from disk, so an in-process patch never reaches
# it. Mutation-test it by editing staging.sql itself (and restoring it), as in DECISION_LOG.md.

all_red = True


def expect_red(label: str, test_name: str) -> None:
    global all_red
    try:
        getattr(tc, test_name)()
        outcome = "STILL GREEN (test is vacuous!)"
        all_red = False
    except AssertionError:
        outcome = "red, as it should be"
    print(f"{label}\n   -> {test_name}: {outcome}")


for label, (old, new, test_names) in SQL_MUTATIONS.items():
    assert ORIGINAL_SQL.count(old) == 1, f"mutation target not found exactly once: {label}"
    with tempfile.TemporaryDirectory() as d:
        mutated = Path(d) / "staging_mutated.sql"
        mutated.write_text(ORIGINAL_SQL.replace(old, new))
        pipeline.STAGING_SQL = mutated
        db = Path(d) / "mutated.duckdb"
        pipeline.build_database(db, tc.PARQUET, "t.xlsx", 541909, "abc").close()
        tc.BASE_DB = db
        for name in test_names:
            expect_red(label, name)
    pipeline.STAGING_SQL = ROOT / "staging.sql"
    tc.BASE_DB = REAL_DB

# Python-layer mutation: an evaluate_checks that forgets NULL violation counts.
real_eval = pipeline.evaluate_checks
pipeline.evaluate_checks = lambda rows: [r for r in real_eval(rows) if r[2] is not None]
expect_red("ignore NULL violation counts in evaluate_checks", "test_null_violation_count_fails")
pipeline.evaluate_checks = real_eval

print("\nALL MUTATIONS CAUGHT" if all_red else "\nSOME MUTATIONS NOT CAUGHT")
sys.exit(0 if all_red else 1)
