"""Mutation check for tests/test_app.py: break one thing in app.py at a time (in a temporary copy
placed next to it, deleted afterwards) and confirm the matching test goes red.

    python tests/mutation_check_app.py     # needs data/retail.duckdb (run pipeline.py first)
"""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("test_app", ROOT / "tests" / "test_app.py")
ta = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ta)

ORIGINAL = (ROOT / "app.py").read_text()
MUTANT = ROOT / "_app_mutant.py"      # lives next to app.py so ROOT/DB resolve; removed in `finally`

# label: (text to find, replacement, tests that must go red)
MUTATIONS = {
    "net revenue tile shows gross sales": (
        'st.metric("Net revenue", money(rev.net))', 'st.metric("Net revenue", money(rev.gross))',
        ["test_unfiltered_tiles_equal_the_kpi_views"]),
    "country filter never reaches the macros": (
        'args.append(str_sql(country) if country else "NULL")', 'args.append("NULL")',
        ["test_one_country_tile_equals_that_countrys_row_in_the_table"]),
    "country table ignores the date range": (
        "{fn('fn_revenue_by_country', with_country=False)}", "fn_revenue_by_country()",
        ["test_country_table_follows_the_date_range_but_not_the_country_filter"]),
    "partial-month marker label removed": (
        "**Partial-month marker:**", "**Note:**",
        ["test_required_labels_are_on_the_page"]),
    "pooled-retention definition removed": (
        "The tile is **pooled**", "The tile is the rate",
        ["test_required_labels_are_on_the_page"]),
    "customer-country note removed": (
        "first sale invoice", "first invoice",
        ["test_required_labels_are_on_the_page"]),
    "app recomputes net revenue in pandas": (
        "money(rev.net)", "money(monthly.net_revenue.sum())",
        ["test_app_calls_the_macros_and_does_no_arithmetic_of_its_own"]),
    "few-orders warning removed": (
        'if aov.orders < FEW_ORDERS else ""', 'if False else ""',
        ["test_country_with_very_few_orders"]),
    "no-retention-months message removed": (
        "No retention months in this selection", "Nothing to show",
        ["test_single_month_range_has_no_retention_and_no_crash"]),
    "retention chart loses the partial marker colour": (
        '{True: "partial month", False: "complete month"}',
        '{True: "complete month", False: "complete month"}',
        ["test_range_containing_only_the_partial_month_pair", "test_unfiltered_charts_carry_exactly_the_kpi_view_data"]),
}

all_red = True
try:
    for label, (old, new, test_names) in MUTATIONS.items():
        assert ORIGINAL.count(old) == 1, f"mutation target not found exactly once: {label}"
        MUTANT.write_text(ORIGINAL.replace(old, new))
        ta.APP = MUTANT
        print(label)
        for name in test_names:
            try:
                getattr(ta, name)()
                outcome = "STILL GREEN (test is vacuous!)"
                all_red = False
            except Exception:
                outcome = "red, as it should be"
            print(f"   -> {name}: {outcome}")
finally:
    MUTANT.unlink(missing_ok=True)

print("\nALL MUTATIONS CAUGHT" if all_red else "\nSOME MUTATIONS NOT CAUGHT")
sys.exit(0 if all_red else 1)
