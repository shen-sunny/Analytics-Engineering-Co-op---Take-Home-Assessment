# Online Retail analytics: pipeline, metrics layer and dashboard

An end-to-end analytics solution on the UCI Online Retail dataset (a UK online retailer, 1 Dec 2010 to
9 Dec 2011, 541,909 invoice lines): load and validate the source, build a tested data model, define five
KPIs once in SQL, and show them on a filterable dashboard.

**What works** (all run and tested here): the pipeline, the staging model with its data-quality gate, the five
KPIs, the Streamlit dashboard, and the exports in `dashboard.pdf`. **What does not exist:** a public dashboard
link (not deployed; see "Deferred"). The PDF and a runnable app are provided instead.

## Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate     # developed on Python 3.14
pip install -r requirements.txt                        # versions are pinned
python pipeline.py                                     # download, clean, load, check (about 10 s after the download)
streamlit run app.py                                   # the dashboard
```

No other steps are needed. A fresh copy of the repo (no `.venv`, no `data/`) was built exactly this way,
including the download, and the dashboard tests passed there. `pipeline.py` exits non-zero if any
data-quality check fails.

`python pipeline.py --source FILE.xlsx` uses a local copy of the spreadsheet instead of downloading it. It
must contain exactly the 541,909 rows UCI documents for this dataset, otherwise the run fails by design.

To check everything (needs `data/retail.duckdb`, so run the pipeline first):

```bash
python tests/test_checks.py          # 14 tests of the pipeline and its data-quality gate
python tests/test_metrics.py         # 17 tests of the KPI definitions
python tests/test_app.py             # 15 headless tests of the dashboard
python regression_check.py           # profiling numbers re-derived through the staging tables
python verification/classification_crosscheck.py     # independent pandas re-classification of every row
python tests/mutation_check.py && python tests/mutation_check_metrics.py && python tests/mutation_check_app.py
```

## Repository layout

| Path | What it is |
|---|---|
| `pipeline.py` | Download, extract, Parquet copy, DuckDB load, run SQL, report checks, set the exit code |
| `staging.sql` | Clean table with row classification and flags, reference tables, data-quality checks (`chk_results`) |
| `metrics_definitions.sql` | Grain views, KPI table macros, the five `kpi_*` views, metric checks (`chk_metrics`) |
| `metrics_documentation.md` | For each KPI: definition, SQL logic, refresh needs, known limitations |
| `app.py`, `.streamlit/` | The dashboard (every number comes from a SQL macro) |
| `dashboard.pdf`, `dashboard_screenshots/` | Dashboard export: one page unfiltered, one filtered (France, Mar to Sep 2011) |
| `tests/` | Acceptance tests and "mutation checks" that prove the tests can fail |
| `verification/` | Independent cross-check, the script that produces every figure quoted in the docs, the exporter |
| `profile_data.py`, `profiling_output.txt`, `regression_check.py` | Read-only data profiling and the regression diff that ties it to staging |
| `DECISION_LOG.md`, `TIME_LOG.md` | Every decision with its evidence; time by task |

`data/` (download, Parquet copy, DuckDB file) is generated and git-ignored.

## Architecture

```
UCI zip --> xlsx --> Parquet copy ----> raw_retail (untouched, + source_row) --+
 (HTTPS)  (fixed     (typed, rebuilt     load_audit (rows, SHA-256)           |
          path)       each run)                                               v
                                   staging.sql: stg_transactions  <--  ref_non_product_rules
                                   one row per source row:             ref_reversal_overrides (1 row)
                                   line_type + flags, nothing deleted
                                          |  chk_results (fail/warn)
                                          v
                       metrics_definitions.sql: grain views (order, customer-month,
                       customer country, product description, revenue lines,
                       merchandise lines)
                                          |
                          fn_* table macros (date + country filters)
                              |                          |
                 5 unfiltered kpi_* views          app.py (Streamlit) calls the
                 + chk_metrics reconciliations     same macros with filters
```

A failed check in either `chk_results` or `chk_metrics` stops the pipeline with a non-zero exit code.

## Data model decisions and trade-offs

| Decision | Why | Trade-off |
|---|---|---|
| **Flag rows, never delete them.** Every source row keeps one precedence-ordered `line_type` (sale, cancellation, stock adjustment, zero price, bad-debt adjustment) plus flags (`is_non_product`, `is_duplicate`, `has_customer`). Each KPI states its own filter. | The assumptions stay inspectable and the row counts reconcile: raw, staging and summaries all hold 541,909 rows. | A bigger table, and every KPI has to state its filters (the merchandise filter is defined once, in the view `v_merchandise_lines`). |
| **DuckDB file, SQL for logic, Python only for I/O.** | The data is a few hundred thousand rows, so filtered queries take milliseconds and nothing needs pre-aggregating. One file is easy to inspect and ship. | Not a shared warehouse. No dbt: its setup would cost more than it gives at this size. |
| **Each KPI is defined once, as a table macro with optional date and country filters.** The five `kpi_*` views call it with no filters; the dashboard calls it with filters. | One code path: the dashboard cannot drift from the documented KPI. Ratio metrics are computed from the grain, never by averaging monthly numbers. | Macros are less familiar to some readers than plain views. |
| **Non-product codes (postage, fees, manual entries, discounts, vouchers) are kept out of product revenue** and reported as "other charges", so net revenue plus other charges equals the sum over every line in the file. | Postage and fees are not merchandise, and nothing silently disappears. | A few rules are judgment calls (`GIFT_*`, `PADS`); both are immaterial and recorded. |
| **Duplicates are flagged, not removed.** | An identical line can be a real repeated scan, and there is no evidence to remove them. Removing them would lower merchandise net revenue by 0.219%. | A small possible overstatement, reported. |
| **No inferred matching of cancellations to sales.** One exception, backed by specific evidence and stored in a reference table: cancellation `C556445` (-£38,970.00, booked under the manual-entry code `M`) is treated as product 22502. | The file has no link between a cancellation and its sale, and amount matches are circumstantial. The exception has the same customer, the exact amount, 3 minutes between the lines, and no other line anywhere with that amount. Without it, product 22502 would rank 9th instead of 169th. | The other 9 amount-matched candidates (£22,781.13, 0.234% of merchandise net revenue) are left as booked and listed as unverified. A correction like this is a manual evidence table, not an algorithm. |
| **Retention is month-over-month** (of customers who bought in month M, the share who bought in M+1), shown as a pooled rate. | It matches the brief literally and gives one number per month. A cohort view would be misleading: the data starts in December 2010, so every customer first seen then would look "new". | "Consecutive months" is literal: a customer who returns after a one-month gap counts as not retained. |
| **Customer country** is the country of the customer's first sale invoice (or first cancellation if they never bought). | A deterministic rule with no tie to break. 8 customers appear in more than one country. | Customer-level KPIs by country need not match the invoice-level revenue table; the dashboard says so. |
| **AOV is gross order value per non-cancelled invoice, shown as mean and median.** | Counting cancellation invoices as orders would make the average meaningless. | Two giant orders that were later fully reversed still count: they lower the overall mean by 2.38% if excluded, but by 11.40% in January 2011 and 27.28% in December 2011. The median barely moves. |

## What the data looked like

Found by profiling before any KPI was written (`profiling_output.txt`):
- 541,909 rows, 25,900 invoices, 4,372 customers, 3,958 stock codes. The data ends on 9 December 2011, so
  December is incomplete.
- **24.93% of rows have no customer ID**, but they hold less revenue: 16.37% of gross sales (14.70% of
  merchandise sales). Earlier in the work I had assumed "about 25% of revenue"; profiling corrected that.
- 9,288 lines on 3,836 invoices are cancellations (invoice numbers starting with `C`), and 3 lines are bad-debt
  adjustments. There are 1,336 stock-adjustment lines, all priced zero, and 2,515 zero-price lines in total.
- A negative-quantity line with a positive price but no `C` prefix, which I expected might exist, does not
  occur (the class is kept as a guard).
- Two enormous order/cancellation pairs (80,995 and 74,215 units) net to zero but distort gross sales and the
  mean order value; a third large cancellation was booked under a different stock code (the 22502 case above).
- Some stock codes differ only by letter case; they are merged, which takes the distinct codes from 4,070 to
  3,958 (trimming whitespace alone merges nothing).

## The five KPIs (full definitions, SQL logic, refresh needs and caveats in `metrics_documentation.md`)

As built, over the whole period and all countries:

| KPI | Value |
|---|---|
| Monthly revenue (net of cancellations, merchandise only) | £9,753,738.88 in total: gross £10,271,433.06, cancellations -£517,694.18. Other charges -£5,990.95 are reported separately. |
| Customer retention (pooled, month over month) | 39.32% (4,227 of 10,749 customer-months, 11 months); monthly rates range from 30.94% to 45.34%. The last point (Nov to Dec 2011, 22.29%) is flagged partial and excluded. |
| Average order value | mean £519.47, median £302.59, over 19,773 orders |
| Observed customer revenue (CLV proxy) | 4,362 customers; mean £1,890.81, median £645.68 |
| Top product by revenue | 22423 REGENCY CAKESTAND 3 TIER, £164,762.19 |

Caveats worth knowing before reading a number: cancellations are booked in the month they were issued; customers
without an ID appear in revenue, AOV and products but not in retention or customer revenue; the "CLV" figure is
observed revenue in a one-year window, not a forecast.

## Dashboard

`streamlit run app.py` opens a single page: five KPI tiles (AOV and customer revenue each show mean and median),
monthly net revenue and retention lines, the top 10 products, a revenue-by-country table, and a date-range and a
country filter. Tiles show the value over the selected range. Filters can also be preset in the URL, for example
`?country=France&from=2011-03-01&to=2011-09-30`.

- **The PDF** (`dashboard.pdf`) has two pages: unfiltered, and filtered to France for March to September 2011. It
  shows only the top 10 of the 38 countries; the full table is in the live app and in the SQL macro
  `fn_revenue_by_country`.
- **Where the numbers come from:** the app does no arithmetic. Every value is a call to a SQL macro, and a test
  forbids aggregation in the app's Python.
- **Refreshing:** rerun `python pipeline.py`, then reload the page; no restart is needed (tested by rebuilding
  the database underneath a running session, in-process rather than in a live browser). To regenerate the PDF:
  `python verification/export_dashboard.py` (needs Chrome or Chromium).

## How I checked the work

- **Reconciliations run on every build** (and fail the build): net revenue plus other charges equals the sum of
  quantity times price over the raw table; customer revenue, product revenue and the country table each add up
  to the same totals; row counts match at every stage; the row count equals the 541,909 UCI documents.
- **Tests of the checks themselves.** "Mutation checks" break a rule on purpose and confirm the matching test
  turns red: 5 mutations for the pipeline gate, 11 for the metrics, 10 for the dashboard, all caught.
- **Independent re-computation:** every row re-classified in pandas (0 mismatches against the SQL); retention
  re-derived by separate SQL from the raw table; the KPI macros compared with pandas under several filters.
- **Every figure quoted in the documentation** is produced by `verification/readme_figures.py` into
  `verification/readme_figures_output.txt`.
- **Several checks I wrote could not fail** (a test reporting `tail`'s exit code, a diff against an empty
  output, assertions ending `or True`, a blank screenshot that reported success), or passed for the wrong reason
  (a truncation test rescued by an unrelated check). Each was found and fixed; `DECISION_LOG.md` lists all
  eight with how each was caught. A dashboard bug, a share column showing the UK at under 1% instead of 84.71%,
  passed 15 value-based tests and was found only by looking at the page.

## Time spent

Working time was about 4 hours by my estimate (planning under 30 minutes included): about 3 h 45 min to
finish the README, then about 15 minutes for a final review for redundancy, which puts the total at the top of
the 3 to 4 hour box. The table includes the unplanned items. These are estimates, not stopwatch
readings, and the initial setup was not timed separately. Detail in `TIME_LOG.md`.

| Task | Planned | Estimate |
|---|---|---|
| Scoping and planning | not planned | under 30 min |
| Setup, download, Parquet copy, source fingerprint | 20 min | not timed separately (about 3 min for the later amendment) |
| Data profiling and evidence checks (including the 22502 correction) | 20 min | about 26 min |
| Pipeline, staging, data-quality gate, tests, regression diff (Step 1-2) | 50 min | about 73 min |
| Metrics layer, documentation, metric tests (Step 3-4) | 60 min | about 19 min |
| Dashboard, tests, exports (Step 5) | 35 min | about 40 min |
| README and final log, repository housekeeping | 20 min | about 35 min |
| Final redundancy review and cleanup, with before/after proof that no number changed | not planned | about 15 min |

Priorities: correctness of the cleaned model first (every KPI inherits its decisions), then reusable KPI
definitions, then a minimal dashboard with no styling beyond readability. Time went over plan in Step 1-2 and
Step 5 because I spent it on proving the checks could fail and on visual review.

## Deferred, and what I would do next

Deferred because it was optional or outside the time box (none of it is claimed as working):

- **A public dashboard link.** Not deployed. Streamlit Community Cloud would need the database built at startup
  or committed, since `data/` is generated; I did not try it. The PDF and the runnable app stand in for it.
- **Cohort retention.** Rejected on data grounds (the window is left-censored), not for lack of time.
- **A monthly AOV chart.** Not built; the tile shows mean and median together because the mean alone is distorted
  in two months. Any future monthly chart must show the median beside the mean.
- **Multi-select country filter, product filter.** One country or all, to keep the retention logic simple.
- **Orchestration, incremental loads, CI.** The dataset is a fixed historical file; a rebuild takes about 10 seconds.

Next, in order:

1. Deploy the dashboard and add the link to this README.
2. Grow the reversal-evidence table with a review process, or build real cancellation-to-sale matching if a
   reference field becomes available. Today one correction is proven and nine are listed as unverified.
3. Schedule a daily rebuild with a freshness check, and run the three test suites and mutation checks in CI.
4. Quantity-aware measures (units per product) once the corrected cancellation line carries a quantity.
5. If history before December 2010 becomes available, add cohort retention and a real customer-lifetime measure.

## How I used AI

I used Claude Code throughout, working in two phases: first scoping and trade-offs with no code, then one small
step at a time, with my review before each next step. I made the scope and design decisions; the assistant wrote
most of the code and tests. I did not accept its checks at face value: I had it test its own tests and reviewed
the evidence for each decision. The decision log (`DECISION_LOG.md`) records what was decided, what number
justified it, what was corrected along the way, and how each problem was caught.
