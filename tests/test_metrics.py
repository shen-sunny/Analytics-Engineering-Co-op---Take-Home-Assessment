"""Tests for metrics_definitions.sql (Step 3-4).

Two kinds of evidence:
  1. A tiny synthetic dataset where every expected number was worked out by hand
     (retention edge cases, country fallback, CLV reconciliation, description tie-break).
  2. The real database, compared with an independent pandas implementation, unfiltered and
     filtered by country and date.

    python tests/test_metrics.py        # plain runner (needs data/retail.duckdb: run pipeline.py)
    pytest tests/test_metrics.py
"""
import sys
from datetime import date
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
METRICS_SQL = ROOT / "metrics_definitions.sql"
BASE_DB = ROOT / "data" / "retail.duckdb"


# ------------------------------------------------------------------ helpers
def sql_args(p_from=None, p_to=None, p_country=None) -> str:
    """Literal macro arguments (macros cannot take bound parameters reliably)."""
    def lit(v, kind):
        if v is None:
            return "NULL"
        return f"DATE '{v}'" if kind == "date" else "'" + str(v).replace("'", "''") + "'"
    return f"{lit(p_from, 'date')}, {lit(p_to, 'date')}, {lit(p_country, 'str')}"


def query(con, macro: str, **kw) -> pd.DataFrame:
    args = sql_args(**kw)
    if macro == "fn_revenue_by_country":          # the table shows every country: no country argument
        assert kw.get("p_country") is None
        args = args.rsplit(", ", 1)[0]
    df = con.execute(f"SELECT * FROM {macro}({args})").df()
    for col in ("month", "next_month"):
        if col in df:
            df[col] = pd.to_datetime(df[col]).dt.date
    return df


# ------------------------------------------------------------------ 1. synthetic data
def synthetic_db() -> duckdb.DuckDBPyConnection:
    """Months Jan-Apr 2011; data ends 2011-04-15, so April is a partial month.

    Customers: A,B (UK), C,D,E (FR), G (UK; its first line was a Spain cancellation, but its
    first SALE is UK), F (Germany; cancellation only, no sale). One sale has no customer.
    """
    rows = []

    def add(inv, ts, cust, country, ltype, amount, code, desc=None, non_product=False):
        rows.append(dict(source_row=len(rows), invoice_no=inv, invoice_ts=pd.Timestamp(ts),
                         country=country, customer_id=cust, line_type=ltype, line_amount=amount,
                         effective_stock_code=code, description=desc, is_non_product=non_product))

    add("S1", "2011-01-05 10:00", "A", "UK", "sale", 100.0, "X1", "ALPHA")
    add("S1", "2011-01-05 10:00", "A", "UK", "sale", 10.0, "POST", "POSTAGE", True)
    add("S2", "2011-01-06 10:00", "B", "UK", "sale", 200.0, "X1", "ALPHA")
    add("S3", "2011-01-07 10:00", "C", "FR", "sale", 600.0, "X2", "GAMMA")
    add("C1", "2011-01-10 10:00", "G", "Spain", "cancellation", -20.0, "X2", "GAMMA")
    add("C2", "2011-01-12 10:00", "F", "Germany", "cancellation", -30.0, "X3", None)
    add("S7", "2011-02-01 10:00", "G", "UK", "sale", 80.0, "X3", None)
    add("S4", "2011-02-03 10:00", "A", "UK", "sale", 50.0, "X1", "BETA")
    add("S5", "2011-02-04 10:00", "B", "UK", "sale", 50.0, "X1", "BETA")
    add("S6", "2011-02-05 10:00", "D", "FR", "sale", 300.0, "X2", "GAMMA")
    add("S12", "2011-02-10 10:00", None, "UK", "sale", 25.0, "X3", None)
    add("S8", "2011-03-02 10:00", "A", "UK", "sale", 70.0, "X3", None)
    add("S9", "2011-03-03 10:00", "C", "FR", "sale", 90.0, "X2", "GAMMA")
    add("C3", "2011-03-04 10:00", "B", "UK", "cancellation", -50.0, "X1", None)
    add("S10", "2011-04-05 10:00", "A", "UK", "sale", 10.0, "X2", "DELTA")
    add("S11", "2011-04-15 10:00", "E", "FR", "sale", 400.0, "X3", None)

    df = pd.DataFrame(rows)
    df["invoice_month"] = df["invoice_ts"].dt.to_period("M").dt.to_timestamp().dt.date
    df["has_customer"] = df["customer_id"].notna()
    df["in_revenue_scope"] = df["line_type"].isin(["sale", "cancellation"])
    con = duckdb.connect()
    con.register("syn", df)
    con.execute("CREATE TABLE stg_transactions AS SELECT * FROM syn")
    con.execute(METRICS_SQL.read_text())
    return con


def test_synthetic_monthly_revenue():
    con = synthetic_db()
    m = query(con, "fn_monthly_revenue").set_index("month")
    jan, mar = m.loc[date(2011, 1, 1)], m.loc[date(2011, 3, 1)]
    assert (jan.gross_sales, jan.cancellations, jan.net_revenue, jan.other_charges) == (900, -50, 850, 10)
    assert (mar.gross_sales, mar.cancellations, mar.net_revenue) == (160, -50, 110)
    fr = query(con, "fn_monthly_revenue", p_country="FR").set_index("month")
    assert fr.loc[date(2011, 1, 1)].gross_sales == 600          # invoice-country filter


def test_synthetic_retention_edge_cases():
    con = synthetic_db()
    r = query(con, "fn_retention").set_index("month")
    # Jan: A,B,C active, A and B return in Feb. Feb: A,B,D,G active, only A returns in Mar
    # (B's March line is a cancellation, which is not a purchase). Mar: A,C active, only A returns.
    assert list(r.active_customers) == [3, 4, 2] and list(r.retained_customers) == [2, 1, 1]
    assert date(2011, 4, 1) not in r.index                      # M+1 must exist in the data
    assert list(r.next_month_is_partial) == [False, False, True]   # Mar -> Apr(partial)
    t = query(con, "fn_retention_tile").iloc[0]
    assert t.pooled_retention_rate == 3 / 7                     # pooled, partial month excluded
    assert (t.months_included, t.months_excluded_as_partial) == (2, 1)


def test_synthetic_retention_date_range_shows_month_only_if_next_month_in_range():
    con = synthetic_db()
    r = query(con, "fn_retention", p_from=date(2011, 2, 10), p_to=date(2011, 3, 20))
    assert list(r.month) == [date(2011, 2, 1)]                  # Jan: before range; Mar: Apr outside
    assert (r.active_customers[0], r.retained_customers[0]) == (4, 1)


def test_synthetic_retention_country_filter_uses_customer_country():
    con = synthetic_db()
    uk = query(con, "fn_retention", p_country="UK")
    assert list(uk.active_customers) == [2, 3, 1] and list(uk.retained_customers) == [2, 1, 1]
    fr = query(con, "fn_retention", p_country="FR")
    assert list(fr.active_customers) == [1, 1, 1] and list(fr.retained_customers) == [0, 0, 0]


def test_synthetic_customer_country_prefers_first_sale_then_falls_back():
    con = synthetic_db()
    c = dict(con.execute("SELECT customer_id, customer_country FROM v_customer_country").fetchall())
    assert c["G"] == "UK"        # first line was a Spain cancellation, but the first SALE is UK
    assert c["F"] == "Germany"   # no sale at all: falls back to the first cancellation
    assert c["C"] == "FR"


def test_synthetic_customer_revenue_left_join_and_reconciliation():
    con = synthetic_db()
    clv = query(con, "fn_customer_revenue").set_index("customer_id")
    assert dict(clv.net_revenue) == {"A": 230, "B": 200, "C": 690, "D": 300, "E": 400, "G": 60, "F": -30}
    assert clv.loc["F", "has_sale_in_range"] == False and clv.loc["G", "has_sale_in_range"] == True  # noqa: E712
    assert clv.customer_country.notna().all()                   # LEFT JOIN: nobody lost, nobody unplaced
    merch_with_customer = con.execute(
        "SELECT SUM(line_amount) FROM stg_transactions WHERE customer_id IS NOT NULL "
        "AND NOT is_non_product AND line_type IN ('sale','cancellation')").fetchone()[0]
    assert clv.net_revenue.sum() == merch_with_customer == 1850
    tile = query(con, "fn_customer_revenue_tile").iloc[0]
    assert (tile.customers, tile.customers_without_a_sale_in_range) == (7, 1)
    de = query(con, "fn_customer_revenue", p_country="Germany")
    assert list(de.customer_id) == ["F"]


def test_synthetic_aov_mean_and_median():
    con = synthetic_db()
    m = query(con, "fn_aov").set_index("month")
    jan, feb = m.loc[date(2011, 1, 1)], m.loc[date(2011, 2, 1)]
    # POSTAGE on S1 is non-product, so order S1 is worth 100, not 110
    assert (jan.orders, jan.mean_order_value, jan.median_order_value) == (3, 300, 200)
    assert (feb.orders, feb.mean_order_value, feb.median_order_value) == (5, 101, 50)
    tile = query(con, "fn_aov_tile").iloc[0]
    # 12 orders worth 900 + 505 + 160 + 410 = 1975; sorted values 10,25,50,50,70,80,90,100,200,300,400,600
    assert tile.orders == 12 and tile.mean_order_value == 1975 / 12 and tile.median_order_value == 85
    # cancellation invoices are not orders: C1..C3 never appear
    assert con.execute("SELECT COUNT(*) FROM v_order WHERE invoice_no LIKE 'C%'").fetchone()[0] == 0


def test_synthetic_top_products_rank_and_description_rule():
    con = synthetic_db()
    p = query(con, "fn_top_products").set_index("stock_code")
    assert list(p.index) == ["X2", "X3", "X1"] and list(p.revenue_rank) == [1, 2, 3]
    assert (p.net_revenue["X2"], p.net_revenue["X3"], p.net_revenue["X1"]) == (980, 545, 350)
    assert "POST" not in p.index                                # non-product never ranks
    assert p.description["X1"] == "BETA"     # ALPHA and BETA tie at 2 lines: most recent wins
    assert p.description["X2"] == "GAMMA"    # most frequent beats the latest one-off (DELTA)
    assert p.description["X3"] == "X3"       # no description at all: falls back to the code


def test_synthetic_revenue_by_country():
    con = synthetic_db()
    c = query(con, "fn_revenue_by_country").set_index("country")
    # Merchandise sales + cancellations by INVOICE country; the POST line is non-product and left out.
    # UK 100+200+80+50+50+25+70-50+10 = 535; FR 600+300+90+400 = 1390; cancellation-only Spain -20, Germany -30.
    assert list(c.index) == ["FR", "UK", "Spain", "Germany"]            # ordered by net revenue, descending
    assert list(c.net_revenue) == [1390, 535, -20, -30]
    assert list(c.orders) == [4, 8, 0, 0]                                # cancellation-only countries have no orders
    assert c.net_revenue.sum() == 1875 == query(con, "fn_monthly_revenue").net_revenue.sum()
    jan = query(con, "fn_revenue_by_country", p_from=date(2011, 1, 1), p_to=date(2011, 1, 31)).set_index("country")
    assert dict(jan.net_revenue) == {"FR": 600, "UK": 300, "Spain": -20, "Germany": -30}


def test_synthetic_all_checks_pass():
    con = synthetic_db()
    bad = con.execute("SELECT check_name, violations FROM chk_metrics "
                      "WHERE severity = 'fail' AND (violations IS NULL OR violations > 0)").fetchall()
    assert bad == [], bad


def test_synthetic_views_equal_unfiltered_macros():
    con = synthetic_db()
    for view, macro in [("kpi_monthly_revenue", "fn_monthly_revenue"), ("kpi_customer_retention", "fn_retention"),
                        ("kpi_aov", "fn_aov"), ("kpi_customer_revenue", "fn_customer_revenue"),
                        ("kpi_top_products", "fn_top_products")]:
        a = con.execute(f"SELECT * FROM {view}").df()
        b = con.execute(f"SELECT * FROM {macro}()").df()
        pd.testing.assert_frame_equal(a, b)


# ------------------------------------------------------------------ 2. real data vs pandas
_cache: dict = {}


def real():
    """(connection, staging dataframe) built once."""
    if not _cache:
        con = duckdb.connect(str(BASE_DB), read_only=True)
        stg = con.execute("SELECT * FROM stg_transactions").df()
        stg["invoice_month"] = pd.to_datetime(stg["invoice_month"]).dt.date
        _cache["con"], _cache["stg"] = con, stg
    return _cache["con"], _cache["stg"]


def in_selection(df, p_from, p_to, country_col, p_country):
    d = pd.to_datetime(df["invoice_ts"]).dt.date if "invoice_ts" in df else None
    mask = pd.Series(True, index=df.index)
    if p_from is not None:
        mask &= d >= p_from
    if p_to is not None:
        mask &= d <= p_to
    if p_country is not None:
        mask &= df[country_col] == p_country
    return mask


SELECTIONS = [dict(), dict(p_country="France"),
              dict(p_from=date(2011, 3, 1), p_to=date(2011, 9, 30)),
              dict(p_from=date(2011, 3, 15), p_to=date(2011, 11, 20), p_country="Germany")]


def test_real_monthly_revenue_matches_pandas():
    con, stg = real()
    for sel in SELECTIONS:
        d = stg[stg.line_type.isin(["sale", "cancellation", "bad_debt_adjustment"])]
        d = d[in_selection(d, sel.get("p_from"), sel.get("p_to"), "country", sel.get("p_country"))]
        merch = d[~d.is_non_product]
        exp = pd.DataFrame({
            "gross_sales": merch[merch.line_type == "sale"].groupby("invoice_month").line_amount.sum(),
            "cancellations": merch[merch.line_type == "cancellation"].groupby("invoice_month").line_amount.sum(),
            "other_charges": d[d.is_non_product].groupby("invoice_month").line_amount.sum()}).fillna(0)
        exp["net_revenue"] = exp.gross_sales + exp.cancellations
        got = query(con, "fn_monthly_revenue", **sel).set_index("month")
        assert set(got.index) == set(exp.index), sel
        for col in ["gross_sales", "cancellations", "net_revenue", "other_charges"]:
            assert np.allclose(got[col].sort_index(), exp[col].sort_index(), atol=1e-6), (col, sel)


def test_real_aov_matches_pandas_and_profiling():
    con, stg = real()
    for sel in SELECTIONS:
        d = stg[(stg.line_type == "sale") & ~stg.is_non_product]
        d = d[in_selection(d, sel.get("p_from"), sel.get("p_to"), "country", sel.get("p_country"))]
        # (the order's timestamp is its MIN; pandas filters on the line's date, so compare
        #  only selections where no invoice straddles a filter edge, true for these dates)
        orders = d.groupby("invoice_no").line_amount.sum()
        tile = query(con, "fn_aov_tile", **sel).iloc[0]
        assert tile.orders == len(orders), sel
        assert np.isclose(tile.mean_order_value, orders.mean()) and np.isclose(tile.median_order_value, orders.median())
    full = query(con, "fn_aov_tile").iloc[0]
    assert (round(full.mean_order_value, 2), round(full.median_order_value, 2)) == (519.47, 302.59)  # profiling Q7e


def test_real_retention_matches_pandas():
    con, stg = real()
    sale = stg[(stg.line_type == "sale") & ~stg.is_non_product & stg.has_customer]
    scope = stg[stg.has_customer & stg.in_revenue_scope].copy()
    scope["is_sale"] = scope.line_type == "sale"
    first = scope.sort_values(["is_sale", "invoice_ts", "invoice_no", "source_row"],
                              ascending=[False, True, True, True]).drop_duplicates("customer_id")
    country_of = dict(zip(first.customer_id, first.country))
    active = sale.groupby("invoice_month").customer_id.apply(set).to_dict()
    months = sorted(active)
    for country in [None, "United Kingdom", "Germany"]:
        got = query(con, "fn_retention", p_country=country).set_index("month")
        for m, nxt in zip(months[:-1], months[1:]):
            a = {c for c in active[m] if country is None or country_of[c] == country}
            b = {c for c in active[nxt] if country is None or country_of[c] == country}
            assert got.loc[m, "active_customers"] == len(a), (m, country)
            assert got.loc[m, "retained_customers"] == len(a & b), (m, country)
        assert len(got) == len(months) - 1
    flags = query(con, "fn_retention").next_month_is_partial
    assert flags.sum() == 1 and flags.iloc[-1]                   # only Nov -> Dec 2011


def test_real_customer_revenue_matches_pandas():
    con, stg = real()
    for sel in SELECTIONS[:3]:
        d = stg[stg.has_customer & ~stg.is_non_product & stg.line_type.isin(["sale", "cancellation"])]
        d = d[in_selection(d, sel.get("p_from"), sel.get("p_to"), "country", None)]
        exp = d.groupby("customer_id").line_amount.sum()
        got = query(con, "fn_customer_revenue", p_from=sel.get("p_from"), p_to=sel.get("p_to")).set_index("customer_id")
        assert len(got) == len(exp) and np.allclose(got.net_revenue.sort_index(), exp.sort_index(), atol=1e-6), sel
        assert got.customer_country.notna().all()


def test_real_top_products_uses_effective_code_and_matches_pandas():
    con, stg = real()
    d = stg[stg.line_type.isin(["sale", "cancellation"]) & ~stg.is_non_product]
    exp = d.groupby("effective_stock_code").line_amount.sum().sort_values(ascending=False)
    got = query(con, "fn_top_products").set_index("stock_code")
    assert np.allclose(got.net_revenue.sort_index(), exp.sort_index(), atol=1e-6)
    assert list(got.index[:10]) == list(exp.index[:10])
    # R7: the corrected 38,970 cancellation leaves 22502 at 12,071.37 (rank 169, not top 10)
    assert round(got.loc["22502", "net_revenue"], 2) == 12071.37 and got.loc["22502", "revenue_rank"] == 169
    assert "M" not in got.index and not got.description.isna().any()


def test_real_metric_checks_pass():
    con, _ = real()
    bad = con.execute("SELECT check_name, violations FROM chk_metrics "
                      "WHERE severity = 'fail' AND (violations IS NULL OR violations > 0)").fetchall()
    assert bad == [], bad


if __name__ == "__main__":
    if not BASE_DB.exists():
        sys.exit("data/retail.duckdb not found: run `python pipeline.py` first")
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS  {name}")
        except Exception as exc:  # report every failure
            failed += 1
            print(f"FAIL  {name}: {type(exc).__name__}: {exc}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
