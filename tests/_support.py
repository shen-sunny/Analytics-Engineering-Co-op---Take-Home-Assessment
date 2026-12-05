"""Helpers shared by the three test files.

one_row / scalar: run a query that must return a row. duckdb's fetchone() can return None, which
would otherwise surface as an opaque "'NoneType' is not subscriptable"; here it is a clear assertion.

run_all: the plain runner (no pytest needed). Each test file ends with
    if __name__ == "__main__":
        run_all(globals(), DB_PATH)
which runs every top-level `test_*` function, prints PASS/FAIL per test, and exits non-zero if any failed.
"""
import sys
from pathlib import Path


def one_row(con, sql: str) -> tuple:
    row = con.execute(sql).fetchone()
    assert row is not None, f"query returned no row: {sql.strip()[:100]}"
    return row


def scalar(con, sql: str):
    return one_row(con, sql)[0]


def run_all(namespace: dict, db_path: Path, message_limit: int = 2000) -> None:
    if not db_path.exists():
        sys.exit(f"data/{db_path.name} not found: run `python pipeline.py` first")
    tests = [(n, f) for n, f in sorted(namespace.items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS  {name}")
        except Exception as exc:  # report every failure, not just the first
            failed += 1
            print(f"FAIL  {name}: {type(exc).__name__}: {str(exc)[:message_limit]}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
