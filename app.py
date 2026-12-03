"""Online Retail KPI dashboard (single page).

Run:  python pipeline.py   then   streamlit run app.py

Every number on this page comes from the SQL macros in metrics_definitions.sql (fn_*). This file
does no arithmetic of its own: aggregates are done in SQL over the macro output, and pandas only
formats and plots. Filters are passed straight into the macros, so the dashboard and the five
unfiltered kpi_* views share one definition of each KPI.

Optional URL parameters preset the filters (for example ?country=France&from=2011-03-01&to=2011-09-30).
"""
import datetime as dt
from pathlib import Path

import altair as alt
import duckdb
import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "data" / "retail.duckdb"
ALL_COUNTRIES = "All countries"
FEW_ORDERS = 30   # below this many orders, mean and median AOV are flagged as unreliable

st.set_page_config(page_title="Online Retail KPIs", layout="wide")
st.markdown("<style>[data-testid='stMetricValue']{font-size:1.55rem}</style>", unsafe_allow_html=True)

if not DB_PATH.exists():
    st.error("data/retail.duckdb not found. Run `python pipeline.py` first, then reload this page.")
    st.stop()

DB_VERSION = DB_PATH.stat().st_mtime_ns   # a rebuilt database invalidates every cache below


@st.cache_resource
def connect(version: int) -> duckdb.DuckDBPyConnection:
    return duckdb.connect(str(DB_PATH), read_only=True)


@st.cache_data(show_spinner=False)
def run(sql: str, version: int) -> pd.DataFrame:
    return connect(version).execute(sql).df()


def q(sql: str) -> pd.DataFrame:
    return run(sql, DB_VERSION)


def date_sql(d: dt.date) -> str:
    return f"DATE '{d.isoformat()}'"


def str_sql(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def money(v) -> str:
    if pd.isna(v):
        return "n/a"
    return f"-£{abs(v):,.2f}" if v < 0 else f"£{v:,.2f}"


def pct(v) -> str:
    return "n/a" if pd.isna(v) else f"{v:.2%}"


def count(v) -> str:
    return "n/a" if pd.isna(v) else f"{int(v):,}"


# ------------------------------------------------------------------ filters
bounds = q("SELECT min_date, max_date FROM v_data_bounds").iloc[0]
min_d, max_d = pd.Timestamp(bounds.min_date).date(), pd.Timestamp(bounds.max_date).date()
countries = q("SELECT DISTINCT country FROM stg_transactions ORDER BY country").country.tolist()
options = [ALL_COUNTRIES] + countries


def url_date(key: str, fallback: dt.date) -> dt.date:
    try:
        return min(max(dt.date.fromisoformat(st.query_params.get(key, "")), min_d), max_d)
    except ValueError:
        return fallback


default_country = st.query_params.get("country", ALL_COUNTRIES)
if default_country not in options:
    default_country = ALL_COUNTRIES

with st.sidebar:
    st.header("Filters")
    picked = st.date_input("Date range", value=(url_date("from", min_d), url_date("to", max_d)),
                           min_value=min_d, max_value=max_d)
    country_pick = st.selectbox("Country", options, index=options.index(default_country))
    st.caption("Every number on the page is the value over this selection.")

if not (isinstance(picked, (tuple, list)) and len(picked) == 2):
    st.info("Pick an end date to complete the date range.")
    st.stop()
start, end = picked
country = None if country_pick == ALL_COUNTRIES else country_pick


def fn(name: str, with_country: bool = True) -> str:
    """SQL text calling one of the fixed macros with the current filters."""
    args = [date_sql(start), date_sql(end)]
    if with_country:
        args.append(str_sql(country) if country else "NULL")
    return f"{name}({', '.join(args)})"


# ------------------------------------------------------------------ data (all aggregation is SQL)
rev = q(f"""SELECT SUM(net_revenue) AS net, SUM(gross_sales) AS gross,
                   SUM(cancellations) AS cancellations, SUM(other_charges) AS other
            FROM {fn('fn_monthly_revenue')}""").iloc[0]
monthly = q(f"SELECT * FROM {fn('fn_monthly_revenue')}")
ret_tile = q(f"SELECT * FROM {fn('fn_retention_tile')}").iloc[0]
retention = q(f"SELECT * FROM {fn('fn_retention')}")
aov = q(f"SELECT * FROM {fn('fn_aov_tile')}").iloc[0]
clv = q(f"SELECT * FROM {fn('fn_customer_revenue_tile')}").iloc[0]
top10 = q(f"SELECT * FROM {fn('fn_top_products')} LIMIT 10")
by_country = q(f"SELECT * FROM {fn('fn_revenue_by_country', with_country=False)}")

# ------------------------------------------------------------------ header and tiles
st.title("Online Retail: KPI dashboard")
st.caption(f"UCI Online Retail data, {min_d:%d %b %Y} to {max_d:%d %b %Y} (December 2011 is incomplete). "
           f"Selection: {start:%d %b %Y} to {end:%d %b %Y}, {country_pick.lower() if country is None else country}.")

c1, c2, c3, c4, c5 = st.columns(5)
with c1:
    st.metric("Net revenue", money(rev.net))
    st.caption(f"Gross {money(rev.gross)} · cancellations {money(rev.cancellations)} · "
               f"other charges {money(rev.other)}")
with c2:
    st.metric("Retention (pooled)", pct(ret_tile.pooled_retention_rate))
    if ret_tile.months_included:
        st.caption(f"{count(ret_tile.customers_retained)} of {count(ret_tile.customers_at_risk)} "
                   f"customers retained, {count(ret_tile.months_included)} months")
    else:
        st.caption("No eligible month in this range.")
with c3:
    st.metric("AOV: mean", money(aov.mean_order_value), help="Average order value: gross merchandise value per non-cancelled invoice")
    st.metric("AOV: median", money(aov.median_order_value))
    few = " (few orders: treat with caution)" if aov.orders < FEW_ORDERS else ""
    st.caption(f"{count(aov.orders)} orders{few}")
with c4:
    st.metric("Customer revenue: mean", money(clv.mean_revenue_per_customer), help="Observed net revenue per customer inside the selection (a CLV proxy, not a forecast)")
    st.metric("Customer revenue: median", money(clv.median_revenue_per_customer))
    st.caption(f"{count(clv.customers)} customers with an ID")
with c5:
    if top10.empty:
        st.metric("Top product (code)", "n/a")
    else:
        st.metric("Top product (code)", top10.iloc[0].stock_code)
        st.caption(f"{top10.iloc[0].description} · net revenue {money(top10.iloc[0].net_revenue)}")

st.caption(
    "**Country filter.** Revenue, AOV and products follow each invoice's country. Retention and observed "
    "customer revenue follow each customer's country: the country of their first sale invoice (or of their "
    "first cancellation if they never bought). Customer-level totals by country therefore need not match the "
    "revenue-by-country table below, and customers without an ID appear in neither.")

# ------------------------------------------------------------------ time series
left, right = st.columns(2)
with left:
    st.subheader("Monthly net revenue")
    if monthly.empty:
        st.info("No merchandise revenue in this selection.")
    else:
        m = monthly.assign(month=pd.to_datetime(monthly.month))
        chart = alt.Chart(m).mark_line(point=True, color="#4c78a8").encode(
            x=alt.X("month:T", title=None, axis=alt.Axis(format="%b %y", tickCount="month", labelOverlap=True)),
            y=alt.Y("net_revenue:Q", title="Net revenue (£)"),
            tooltip=[alt.Tooltip("month:T", format="%B %Y"), alt.Tooltip("gross_sales:Q", format=",.2f"),
                     alt.Tooltip("cancellations:Q", format=",.2f"), alt.Tooltip("net_revenue:Q", format=",.2f"),
                     alt.Tooltip("other_charges:Q", format=",.2f")])
        st.altair_chart(chart, width="stretch")
        st.caption("Net revenue = merchandise sales minus cancellations, booked in the month a cancellation "
                   "was issued. Postage, fees and other non-product charges are excluded from this line.")
with right:
    st.subheader("Customer retention by month")
    if retention.empty:
        st.info("No retention months in this selection: a month is shown only when the following month is "
                "also inside the range, and the last month of data cannot start a pair.")
    else:
        r = retention.assign(month=pd.to_datetime(retention.month), kind=lambda d: d.next_month_is_partial.map(
            {True: "partial month", False: "complete month"}))
        base = alt.Chart(r).encode(
            x=alt.X("month:T", title=None, axis=alt.Axis(format="%b %y", tickCount="month", labelOverlap=True)),
            y=alt.Y("retention_rate:Q", title="Retention", axis=alt.Axis(format="%"), scale=alt.Scale(domain=[0, 0.6])))
        line = base.mark_line(color="#4c78a8")
        points = base.mark_point(filled=True, size=80).encode(
            color=alt.Color("kind:N", title=None, legend=alt.Legend(orient="bottom"), scale=alt.Scale(
                domain=["complete month", "partial month"], range=["#4c78a8", "#f58518"])),
            tooltip=[alt.Tooltip("month:T", format="%B %Y"), alt.Tooltip("retention_rate:Q", format=".2%"),
                     alt.Tooltip("active_customers:Q"), alt.Tooltip("retained_customers:Q")])
        st.altair_chart(line + points, width="stretch")
    st.caption("**Retention** = of the customers who bought in month M, the share who also bought in month M+1. "
               "The tile is **pooled**: customers retained ÷ customers at risk, summed over the months shown "
               "(not an average of monthly rates).")
    st.caption("**Partial-month marker:** the orange point is Nov → Dec 2011. The data ends on 9 December, so "
               "that rate is understated; it is drawn but left out of the tile.")

# ------------------------------------------------------------------ top products and countries
left, right = st.columns([5, 6])
with left:
    st.subheader("Top 10 products by net revenue")
    if top10.empty:
        st.info("No product revenue in this selection.")
    else:
        t = top10.assign(label=top10.description + " (" + top10.stock_code + ")")
        bar = alt.Chart(t).mark_bar(color="#4c78a8").encode(
            y=alt.Y("label:N", sort="-x", title=None, axis=alt.Axis(labelLimit=330)),
            x=alt.X("net_revenue:Q", title="Net revenue (£)"),
            tooltip=[alt.Tooltip("label:N", title="Product"), alt.Tooltip("net_revenue:Q", format=",.2f"),
                     alt.Tooltip("share_of_net_revenue:Q", format=".2%")])
        st.altair_chart(bar, width="stretch")
with right:
    st.subheader("Net revenue by country")
    shown = by_country.style.format({
        "gross_sales": "{:,.2f}", "cancellations": "{:,.2f}", "net_revenue": "{:,.2f}",
        "orders": "{:,.0f}", "share_of_net_revenue": "{:.2%}"})            # display formatting only
    st.dataframe(shown, hide_index=True, width="stretch", height=380, column_config={
        "country": "Country", "gross_sales": "Gross (£)", "cancellations": "Cancellations (£)",
        "net_revenue": "Net (£)", "orders": "Orders", "share_of_net_revenue": "Share"})
    st.caption("Uses the selected dates and ignores the country filter, so every country is listed "
               "(invoice country).")

with st.expander("Data behind the charts"):
    st.markdown("**Monthly revenue** (unrounded values are in the database; shown to the penny)")
    st.dataframe(monthly, hide_index=True, width="stretch")
    st.markdown("**Monthly retention**")
    st.dataframe(retention, hide_index=True, width="stretch")
