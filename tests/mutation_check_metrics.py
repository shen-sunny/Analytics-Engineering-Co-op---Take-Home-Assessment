"""Mutation check for tests/test_metrics.py: break one rule of metrics_definitions.sql at a time
(in a temporary copy) and confirm the matching test goes red. A test that stays green under its
mutation is vacuous.

    python tests/mutation_check_metrics.py     # needs data/retail.duckdb (run pipeline.py first)

Nothing in the repo is modified. Real-data mutations run against a temporary COPY of the database.
"""
import importlib.util
import shutil
import sys
import tempfile
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("test_metrics", ROOT / "tests" / "test_metrics.py")
tm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tm)

ORIGINAL = (ROOT / "metrics_definitions.sql").read_text()
REAL_DB = tm.BASE_DB

# label: (text to find, replacement, synthetic tests that must go red, real-data tests that must go red)
MUTATIONS = {
    "retention counts a cancellation as a purchase": (
        "WHERE has_customer AND line_type = 'sale' AND NOT is_non_product",
        "WHERE has_customer AND line_type IN ('sale', 'cancellation') AND NOT is_non_product",
        ["test_synthetic_retention_edge_cases"], ["test_real_retention_matches_pandas"]),
    "partial final month is never flagged": (
        "        AND d.last_month_is_partial)",
        "        AND FALSE)",
        ["test_synthetic_retention_edge_cases"], []),
    "retention range rule checks month M, not month M+1": (
        "  AND (p_to IS NULL OR CAST(p.month + INTERVAL 1 MONTH AS DATE) <= CAST(date_trunc('month', CAST(p_to AS DATE)) AS DATE))",
        "  AND (p_to IS NULL OR p.month <= CAST(date_trunc('month', CAST(p_to AS DATE)) AS DATE))",
        ["test_synthetic_retention_date_range_shows_month_only_if_next_month_in_range"], []),
    "retention tile averages monthly rates instead of pooling": (
        "SELECT SUM(retained_customers) * 1.0 / NULLIF(SUM(active_customers), 0)   AS pooled_retention_rate,",
        "SELECT AVG(retention_rate)   AS pooled_retention_rate,",
        ["test_synthetic_retention_edge_cases"], []),
    "customer country takes the earliest line, not the first sale": (
        "ORDER BY line_type = 'sale' DESC, invoice_ts, invoice_no, source_row) = 1;",
        "ORDER BY invoice_ts, invoice_no, source_row) = 1;",
        ["test_synthetic_customer_country_prefers_first_sale_then_falls_back"], []),
    "customer country has no cancellation fallback": (
        "WHERE has_customer AND in_revenue_scope\nQUALIFY",
        "WHERE has_customer AND line_type = 'sale'\nQUALIFY",
        ["test_synthetic_customer_revenue_left_join_and_reconciliation",
         "test_synthetic_customer_country_prefers_first_sale_then_falls_back"], []),
    "AOV counts non-product lines in the order value": (
        "FROM stg_transactions\nWHERE line_type = 'sale' AND NOT is_non_product\nGROUP BY invoice_no;",
        "FROM stg_transactions\nWHERE line_type = 'sale'\nGROUP BY invoice_no;",
        ["test_synthetic_aov_mean_and_median"], []),
    "description tie-break prefers the OLDEST use": (
        "ORDER BY COUNT(*) DESC, MAX(invoice_ts) DESC, description) AS rn",
        "ORDER BY COUNT(*) DESC, MAX(invoice_ts) ASC, description) AS rn",
        ["test_synthetic_top_products_rank_and_description_rule"], []),
    "other_charges silently dropped from monthly revenue": (
        "COALESCE(SUM(line_amount) FILTER (WHERE is_non_product), 0)",
        "0",
        ["test_synthetic_monthly_revenue", "test_synthetic_all_checks_pass"], []),
    "top products include non-product codes": (
        "    WHERE line_type IN ('sale', 'cancellation') AND NOT is_non_product\n      AND (p_from IS NULL OR invoice_date >= p_from)\n"
        "      AND (p_to IS NULL OR invoice_date <= p_to)\n      AND (p_country IS NULL OR country = p_country)\n    GROUP BY effective_stock_code",
        "    WHERE line_type IN ('sale', 'cancellation')\n      AND (p_from IS NULL OR invoice_date >= p_from)\n"
        "      AND (p_to IS NULL OR invoice_date <= p_to)\n      AND (p_country IS NULL OR country = p_country)\n    GROUP BY effective_stock_code",
        ["test_synthetic_top_products_rank_and_description_rule"],
        ["test_real_top_products_uses_effective_code_and_matches_pandas"]),
    "country table loses its zero-order countries (COALESCE dropped)": (
        "COALESCE(o.orders, 0)                       AS orders",
        "o.orders                                    AS orders",
        ["test_synthetic_revenue_by_country"], []),
}

all_red = True


def expect_red(label: str, test_name: str) -> None:
    global all_red
    try:
        getattr(tm, test_name)()
        outcome = "STILL GREEN (test is vacuous!)"
        all_red = False
    except Exception:  # any failure counts: AssertionError, or a crash caused by the mutation
        outcome = "red, as it should be"
    print(f"   -> {test_name}: {outcome}")


for label, (old, new, synthetic_tests, real_tests) in MUTATIONS.items():
    assert ORIGINAL.count(old) == 1, f"mutation target not found exactly once: {label}"
    mutated_sql = ORIGINAL.replace(old, new)
    print(label)
    with tempfile.TemporaryDirectory() as d:
        mutated_path = Path(d) / "metrics_mutated.sql"
        mutated_path.write_text(mutated_sql)
        tm.METRICS_SQL = mutated_path                      # the synthetic tests read this path
        for name in synthetic_tests:
            expect_red(label, name)
        if real_tests:
            db_copy = Path(d) / "copy.duckdb"
            shutil.copy(REAL_DB, db_copy)
            con = duckdb.connect(str(db_copy))
            con.execute(mutated_sql)
            con.close()
            tm.BASE_DB = db_copy
            tm._cache.clear()
            for name in real_tests:
                expect_red(label, name)
            tm.BASE_DB = REAL_DB
            tm._cache.clear()
    tm.METRICS_SQL = ROOT / "metrics_definitions.sql"

print("\nALL MUTATIONS CAUGHT" if all_red else "\nSOME MUTATIONS NOT CAUGHT")
sys.exit(0 if all_red else 1)
