# Metrics documentation

Five KPIs, each defined once in [metrics_definitions.sql](metrics_definitions.sql) as a DuckDB table
macro and exposed as an unfiltered view. The dashboard calls the same macros with filters, so there
is one definition of each KPI. Every figure below comes from
[verification/readme_figures_output.txt](verification/readme_figures_output.txt), produced by query
from the built database ("as built" = the full file, 2010-12-01 to 2011-12-09, GBP).

## Conventions shared by all five KPIs

- **Merchandise** means sale and cancellation lines of product codes. Non-product codes (postage `POST`,
  `DOT`, `C2`; manual entries `M`; discounts `D`; samples `S`; `CRUK`; `AMAZONFEE`; `BANK CHARGES`; `B`
  bad debt; `PADS`; `GIFT_*` vouchers) are kept out of product revenue and shown separately as other
  charges. The rules live in `ref_non_product_rules` in [staging.sql](staging.sql), each with a reason.
- **Cancellation** is a line on an invoice whose number starts with `C`. Cancellations are booked in
  the month they were issued. The file has no field linking a cancellation to the sale it reverses, and
  no heuristic matching is done (decision R4).
- **One evidence-backed correction** (decision R7): cancellation `C556445` (-£38,970.00, booked under
  the manual-entry code `M`) is treated as product `22502`. It reverses sale `556444` of the same
  customer, for the exact amount, 3 minutes earlier. Without it, merchandise net revenue would be
  overstated by 0.398% and product 22502 would show as the 9th best seller instead of 169th.
- **Duplicates** (5,257 exact duplicate lines in merchandise scope) are kept in: an identical line can be
  a real repeated scan. Removing them would lower merchandise net revenue by 0.219%.
- **Filters** (all macros): `p_from` / `p_to` are inclusive dates on the invoice date; `p_country` is
  one country or none. Revenue, AOV and products filter on the **invoice's country**; retention and
  customer revenue filter on the **customer's country**, defined as the country of their first sale
  invoice (or, for a customer with no sale, of their first cancellation). 8 of 4,372 customers appear in
  more than one country.
- **Customers without an ID** account for 24.93% of rows, 16.37% of gross sales, and 14.70% of
  merchandise gross sales. They count in revenue, AOV and products, but cannot appear in retention or
  customer revenue.
- **Timestamps** carry no time zone and are used as given. Orders on 43 invoices carry two timestamps one
  minute apart; an order takes the earlier one (never crossing a month).
- **Money columns are unrounded**; the dashboard rounds for display.

Refresh needs below are proposals for a production feed. In this exercise the source is a fixed
historical file, and the whole pipeline (download, load, staging, metrics, checks) rebuilds on demand
with `python pipeline.py` in about 10 seconds once the file is downloaded.

---

## 1. Monthly Revenue

**Business definition.** The money earned from merchandise in each month, after taking out goods that
were cancelled or returned that month. Shown as gross sales, cancellations (negative) and **net revenue**
(the headline). Charges that are not merchandise (postage, fees, discounts, manual entries, bank charges,
gift vouchers, bad-debt adjustments) are reported on their own line, other charges, so that net revenue
plus other charges equals the sum of quantity x price over every line in the file.

**SQL logic.** `kpi_monthly_revenue` = `fn_monthly_revenue()`, from view `v_revenue_lines` (sale,
cancellation and bad-debt lines), grouped by invoice month.
`gross_sales` = sum of sale lines that are not non-product;
`cancellations` = sum of cancellation lines that are not non-product;
`net_revenue` = gross + cancellations; `other_charges` = sum of every non-product line.
Check `metric_revenue_reconciles_to_all_lines` fails the build if net revenue + other charges differs
from the sum over all lines by 1 pence or more.

**As built.** Gross sales £10,271,433.06; cancellations -£517,694.18; **net revenue £9,753,738.88**;
other charges -£5,990.95; all lines £9,747,747.93.

**Refresh and latency.** Daily batch after the day's invoices close (T+1); revenue is additive, so
intraday partial data is safe to show if labelled. A late-arriving cancellation changes the month it is
issued in, not the month of the original sale.

**Known limitations.**
- Returns are booked in the month of the cancellation. A month's net revenue can be reduced by sales
  from an earlier month, or from before the data begins.
- Cancellations cannot be matched to their sales (decision R4). Known cases: the corrected 22502 line
  above; two giant same-code order/cancellation pairs (80,995 units on 2011-12-09 and 74,215 units on
  2011-01-18) that net to zero but inflate both gross sales and cancellations in December 2011 and
  January 2011; and 9 other amount-matched credit lines under non-product codes, totalling £22,781.13
  (0.234% of merchandise net revenue), left as booked because the match is circumstantial (5 of the 9,
  £11,757.00, belong to one repeat customer).
- December 2011 is incomplete (data ends 9 December).
- Revenue is invoiced value, not cash received; no tax, shipping cost or currency conversion is modelled.
- Judgment calls with a measured effect: `GIFT_*` vouchers (£685.81) and `PADS` (£0.00) are classed as
  non-product.

## 2. Customer Retention Rate

**Business definition.** Of the customers who bought something in a month, the share who bought again in
the **next calendar month**. The tile shows the pooled rate across all months shown: total customers
retained divided by total customers at risk, not an average of monthly rates. The month-by-month series
is the chart.

**SQL logic.** `kpi_customer_retention` = `fn_retention()`, `fn_retention_tile()` for the tile.
Activity is a customer with at least one merchandise sale line in the month (view `v_customer_month`);
a cancellation is not a purchase. For each month M, `active_customers` is the number of customers active
in M and `retained_customers` is the number of those also active in M+1.
A month M is shown only when M+1 exists in the data and lies inside the selected date range (the range
is applied to whole calendar months). The month whose M+1 is the final, incomplete month is flagged
`next_month_is_partial` and left out of the tile.

**As built.** Pooled retention **39.32%** (4,227 of 10,749 customer-months at risk, over 11 months).
Monthly rates run from 30.94% to 45.34%. The Nov to Dec 2011 point is 22.29%, flagged partial and
excluded, because December is incomplete.

**Refresh and latency.** Monthly, after the month closes, because M+1 must be complete to judge M; the
most recent point is always provisional until the following month ends.

**Known limitations.**
- Customers without an ID cannot be tracked, so the rate describes identified customers only.
- "Consecutive months" is literal: a customer who returns in M+2 but not M+1 counts as not retained.
- A purchase that is later cancelled still counts as a purchase (no cancellation matching).
- Left-censored: the data starts in December 2010, so there is no cohort view; early months mix new and
  long-standing customers.
- Under a country filter the customer set is fixed by first-sale country; a customer who later buys from
  another country is still in their first country's group.

## 3. Average Order Value (AOV)

**Business definition.** The average amount of merchandise in one order, where an order is one
non-cancelled invoice. Reported as the mean and the median, because a few very large orders pull the mean
well above the typical order.

**SQL logic.** `kpi_aov` = `fn_aov()` (per month) and `fn_aov_tile()` (whole selection), from the order
grain `v_order`: one row per invoice with merchandise sale lines, `order_value` = sum of those lines
(gross, so cancellation invoices are never orders and are not subtracted). The tile is computed from the
orders themselves: a mean or median of monthly values would be wrong.

**As built.** 19,773 orders; **mean £519.47; median £302.59**.
The two giant order/cancellation pairs matter by month, not overall: excluding their two orders lowers
the overall mean by 2.38% (to £507.10) but lowers the mean by **11.40% in January 2011** and **27.28% in
December 2011**, and leaves the median unchanged (£302.59 to £302.58). No other month is affected.
Any monthly AOV chart should show the median next to the mean.

**Refresh and latency.** Daily (T+1), same as revenue. Month-to-date values are provisional.

**Known limitations.**
- Gross, not net of cancellations: an order that is later fully cancelled still counts (the two giant
  invoices above are examples).
- Merchandise lines only; postage and other non-product lines do not add to order value.
- An order is an invoice; one customer's several invoices on a day are several orders.
- Orders without a customer ID are included.

## 4. Observed Customer Revenue (CLV proxy)

**Business definition.** The merchandise revenue each customer generated inside the dataset (and the
selected date range), net of their cancellations. It is a measure of what has been observed, not a
forecast of lifetime value.

**SQL logic.** `kpi_customer_revenue` = `fn_customer_revenue()` (one row per customer),
`fn_customer_revenue_tile()` for the tile. Built from the revenue lines of customers with an ID, summed
per customer, then LEFT JOINed to the customer-country lookup so that no customer can drop out of the
total. Customers whose only lines are cancellations stay in with negative revenue, and `has_sale_in_range`
says whether the customer has a sale in the selection. Check
`metric_customer_revenue_reconciles` requires the customer total to equal merchandise net revenue of
lines that have a customer.

**As built.** 4,362 customers; total £8,247,693.32; **mean £1,890.81 per customer; median £645.68**;
28 customers with no sale in the range (cancellation-only).

**Refresh and latency.** Weekly or monthly is enough; the figure moves slowly and is not time-critical.

**Known limitations.**
- Observed, not predicted: the window is about one year and any history before December 2010 is
  invisible, so a customer who bought before the window and only returned goods inside it shows
  negative revenue.
- Customers without an ID are excluded: they hold 16.37% of gross sales (14.70% of merchandise gross
  sales). The total here is therefore lower than merchandise net revenue.
- 4,372 customers appear in the file, but 10 have no merchandise line, so the population here is 4,362.
  Their lines are non-product cancellations (8 customers, 9 lines), non-product sales such as postage
  (2 customers, 2 lines) or a single zero-price line (1 customer); one customer has lines of two kinds.
- The mean is far above the median (a few large wholesale-style accounts), so the median is the better
  "typical customer" figure.

## 5. Top Products by Revenue

**Business definition.** Products ranked by the net merchandise revenue they contributed (sales less
cancellations). Each product is one stock code, shown with its most common description.

**SQL logic.** `kpi_top_products` = `fn_top_products()`, one row per effective stock code with
`net_revenue`, `gross_sales`, `cancellations`, `revenue_rank` (ties share a rank) and
`share_of_net_revenue`. The dashboard takes the first 10. Non-product codes never rank. The grouping key
is `effective_stock_code`, which equals the raw code except for the one corrected line (decision R7).
Display description (decision M10): the most frequent non-null description of the code, ties broken by
the most recent use, then alphabetically; a code with no description shows the code itself. Stock codes
are normalised with `UPPER(TRIM())`, which merges 112 case variants (trimming alone merges nothing; 110
of those groups verifiably share a description, 2 cannot be checked).
Check `metric_top_products_reconcile` requires the products to add up to merchandise net revenue.

**As built.** Top product: **22423 REGENCY CAKESTAND 3 TIER, £164,762.19**, 1.69% of merchandise net
revenue.

**Refresh and latency.** Daily (T+1). Ranks are stable at the top; low ranks shift as sales arrive.

**Known limitations.**
- Revenue only. No unit measures: the corrected line carries quantity -1, not -60, so unit counts for
  22502 would be inconsistent.
- Cancellations booked under another code are not matched back to their product (see revenue
  limitations); the one proven case is corrected, the 9 circumstantial ones are not.
- 642 stock codes have more than one description, so the displayed name is a convention, not a fact.
- The 16 `DCGS*` codes (£398.45) are treated as real merchandise by choice.
