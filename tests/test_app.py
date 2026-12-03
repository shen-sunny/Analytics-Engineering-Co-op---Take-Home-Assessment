"""Acceptance tests for the dashboard (app.py), run headlessly with Streamlit's AppTest.

    python tests/test_app.py        # plain runner (needs data/retail.duckdb: run pipeline.py first)
    pytest tests/test_app.py

The tests drive the real page: they set the sidebar widgets, read the rendered tiles and tables,
and compare them with values computed straight from the database.
"""
import io
import re
import sys
from datetime import date
from pathlib import Path

import duckdb
import pandas as pd
import pyarrow as pa
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app.py"
DB = ROOT / "data" / "retail.duckdb"
ALL = "All countries"


def db():
    return duckdb.connect(str(DB), read_only=True)


def run_app(country=None, start=None, end=None) -> AppTest:
    at = AppTest.from_file(str(APP), default_timeout=120).run()
    assert not at.exception, [e.value for e in at.exception]
    if start is not None or end is not None or country is not None:
        if start is not None:
            at.sidebar.date_input[0].set_value((start, end))
        if country is not None:
            at.sidebar.selectbox[0].set_value(country)
        at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert not at.error, [e.value for e in at.error]
    return at


def tiles(at) -> dict:
    return {m.label: m.value for m in at.metric}


def texts(at) -> str:
    return " ".join(e.value for e in list(at.caption) + list(at.markdown) + list(at.info))


def money(v):
    return f"-£{abs(v):,.2f}" if v < 0 else f"£{v:,.2f}"


def chart_data(at, column: str) -> pd.DataFrame:
    """The data behind the rendered chart whose dataset has `column` (None-safe: raises if absent)."""
    for chart in at.get("vega_lite_chart"):
        frame = pa.ipc.open_stream(io.BytesIO(chart.proto.datasets[0].data.data)).read_all().to_pandas()
        if column in frame.columns:
            return frame
    raise AssertionError(f"no chart with a {column!r} column on the page")


# ---------------------------------------------------------------- Q38: clean start
def test_clean_start_no_exceptions_and_five_tiles():
    at = run_app()
    t = tiles(at)
    assert len(t) == 7                                # 5 KPI tiles; AOV and customer revenue show mean and median
    assert set(t) == {"Net revenue", "Retention (pooled)", "AOV: mean",
                      "AOV: median", "Customer revenue: mean",
                      "Customer revenue: median", "Top product (code)"}


# ---------------------------------------------------------------- Q39: unfiltered tiles = KPI views
def test_unfiltered_tiles_equal_the_kpi_views():
    t = tiles(run_app())
    con = db()
    net = con.execute("SELECT SUM(net_revenue) FROM kpi_monthly_revenue").fetchone()[0]
    retention = con.execute("SELECT SUM(retained_customers) * 1.0 / SUM(active_customers) "
                            "FROM kpi_customer_retention WHERE NOT next_month_is_partial").fetchone()[0]
    mean, median = con.execute("SELECT AVG(order_value), MEDIAN(order_value) FROM v_order").fetchone()
    cmean, cmedian = con.execute("SELECT AVG(net_revenue), MEDIAN(net_revenue) FROM kpi_customer_revenue").fetchone()
    top = con.execute("SELECT stock_code FROM kpi_top_products ORDER BY revenue_rank, stock_code LIMIT 1").fetchone()[0]
    assert t["Net revenue"] == money(net)
    assert t["Retention (pooled)"] == f"{retention:.2%}"
    assert t["AOV: mean"] == money(mean) and t["AOV: median"] == money(median)
    assert t["Customer revenue: mean"] == money(cmean)
    assert t["Customer revenue: median"] == money(cmedian)
    assert t["Top product (code)"] == top


def test_unfiltered_tables_equal_the_kpi_views():
    at = run_app()
    con = db()
    shown = at.dataframe[0].value                                    # revenue by country
    expected = con.execute("SELECT * FROM fn_revenue_by_country()").df()
    pd.testing.assert_frame_equal(shown.reset_index(drop=True), expected)
    monthly_shown = at.dataframe[1].value                            # inside the "data behind the charts" expander
    pd.testing.assert_frame_equal(monthly_shown.reset_index(drop=True),
                                  con.execute("SELECT * FROM kpi_monthly_revenue").df())


def test_unfiltered_charts_carry_exactly_the_kpi_view_data():
    at = run_app()
    con = db()
    monthly = chart_data(at, "gross_sales")
    assert list(monthly.net_revenue.round(6)) == list(con.execute(
        "SELECT ROUND(net_revenue, 6) FROM kpi_monthly_revenue ORDER BY month").df().iloc[:, 0])
    retention = chart_data(at, "retention_rate")
    assert len(retention) == 12 and list(retention.kind.value_counts().sort_index()) == [11, 1]
    assert list(retention.kind.iloc[:-1].unique()) == ["complete month"]     # only the final point is partial
    top = chart_data(at, "revenue_rank")
    assert list(top.stock_code) == list(con.execute(
        "SELECT stock_code FROM kpi_top_products ORDER BY revenue_rank, stock_code LIMIT 10").df().stock_code)


# ---------------------------------------------------------------- Q40: source of every value
def test_app_calls_the_macros_and_does_no_arithmetic_of_its_own():
    source = APP.read_text()
    for macro in ["fn_monthly_revenue", "fn_retention_tile", "fn_retention", "fn_aov_tile",
                  "fn_customer_revenue_tile", "fn_top_products", "fn_revenue_by_country"]:
        assert f"'{macro}'" in source or f'"{macro}"' in source, macro
    # pandas is used to format and plot only: no aggregation or joining in Python
    for forbidden in [".groupby(", ".sum(", ".mean(", ".median(", ".agg(", ".merge(", ".pivot", ".resample("]:
        assert forbidden not in source, forbidden
    assert re.search(r"SELECT .*FROM \{fn\('fn_monthly_revenue'\)\}", source, re.S)   # net revenue summed in SQL


# ---------------------------------------------------------------- Q41: edge cases
def retention_message(at) -> bool:
    return "No retention months in this selection" in texts(at)


def test_no_country_selected_and_back_again():
    at = run_app(country="France")
    at.sidebar.selectbox[0].set_value(ALL)
    at.run()
    assert not at.exception
    assert tiles(at)["Net revenue"] == tiles(run_app())["Net revenue"]


def test_single_month_range_has_no_retention_and_no_crash():
    at = run_app(start=date(2011, 6, 1), end=date(2011, 6, 30))
    t = tiles(at)
    assert t["Retention (pooled)"] == "n/a" and retention_message(at)
    assert "No eligible month in this range." in texts(at)
    assert t["Net revenue"] != "n/a"                                 # revenue itself is fine


def test_single_day_range():
    at = run_app(start=date(2011, 6, 15), end=date(2011, 6, 15))
    assert tiles(at)["Retention (pooled)"] == "n/a"


def test_range_containing_only_the_partial_month_pair():
    at = run_app(start=date(2011, 11, 1), end=date(2011, 12, 9))     # only Nov -> Dec (partial)
    assert tiles(at)["Retention (pooled)"] == "n/a"        # the partial point never reaches the tile
    assert not retention_message(at)                                # the chart is still drawn ...
    drawn = chart_data(at, "retention_rate")
    assert list(drawn.kind) == ["partial month"]   # ... with just the one marked point
    assert "Partial-month marker" in texts(at)


def test_country_with_very_few_orders():
    con = db()
    country, orders = con.execute("SELECT country, orders FROM fn_revenue_by_country() "
                                  "WHERE orders >= 1 ORDER BY orders, country LIMIT 1").fetchone()
    assert orders == 1
    at = run_app(country=country)
    t = tiles(at)
    assert t["AOV: mean"] == t["AOV: median"] != "n/a"   # one order: mean = median
    assert "few orders" in texts(at)


def test_country_with_no_data_in_the_range():
    con = db()
    country, first_day = con.execute(
        "SELECT country, MIN(invoice_date) FROM v_revenue_lines GROUP BY country "
        "HAVING MIN(invoice_date) > DATE '2011-03-01' ORDER BY country LIMIT 1").fetchone()
    at = run_app(country=country, start=date(2010, 12, 1), end=date(2010, 12, 31))
    t = tiles(at)
    assert con.execute(f"SELECT COUNT(*) FROM fn_monthly_revenue(NULL, DATE '2010-12-31', '{country}')").fetchone()[0] == 0
    assert t["Net revenue"] == "n/a" and t["AOV: mean"] == "n/a" and t["Top product (code)"] == "n/a"
    assert "No merchandise revenue in this selection." in texts(at)


# ---------------------------------------------------------------- Q42: filters reconcile with the tables
def test_one_country_tile_equals_that_countrys_row_in_the_table():
    for country in ["France", "Germany", "United Kingdom"]:
        at = run_app(country=country)
        table = at.dataframe[0].value
        row = table[table.country == country].iloc[0]
        assert tiles(at)["Net revenue"] == money(row.net_revenue), country


def test_country_table_follows_the_date_range_but_not_the_country_filter():
    at = run_app(country="France", start=date(2011, 3, 1), end=date(2011, 5, 31))
    expected = db().execute("SELECT * FROM fn_revenue_by_country(DATE '2011-03-01', DATE '2011-05-31')").df()
    pd.testing.assert_frame_equal(at.dataframe[0].value.reset_index(drop=True), expected)
    assert len(expected) > 5                                         # every country is listed, not just France


def test_one_month_tile_equals_that_months_value_in_the_series():
    at = run_app(start=date(2011, 5, 1), end=date(2011, 5, 31))
    series = at.dataframe[1].value                                   # the monthly series behind the chart
    assert len(series) == 1
    may = db().execute("SELECT net_revenue FROM kpi_monthly_revenue WHERE month = DATE '2011-05-01'").fetchone()[0]
    assert tiles(at)["Net revenue"] == money(series.iloc[0].net_revenue) == money(may)


# ---------------------------------------------------------------- Q43: labels on the page
def test_required_labels_are_on_the_page():
    text = texts(run_app())
    assert "The tile is **pooled**" in text and "customers retained ÷ customers at risk" in text   # retention definition
    assert "Partial-month marker" in text and "Nov → Dec 2011" in text and "9 December" in text      # partial marker
    assert "first sale invoice" in text and "customer's country" in text                           # customer-level country note


if __name__ == "__main__":
    if not DB.exists():
        sys.exit("data/retail.duckdb not found: run `python pipeline.py` first")
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS  {name}")
        except Exception as exc:  # report every failure
            failed += 1
            print(f"FAIL  {name}: {type(exc).__name__}: {str(exc)[:300]}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
