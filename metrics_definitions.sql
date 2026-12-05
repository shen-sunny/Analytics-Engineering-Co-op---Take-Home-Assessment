-- metrics_definitions.sql: grain views, KPI table macros, five KPI views, metric checks.
-- DuckDB dialect. Executed by pipeline.py after staging.sql; reads only stg_transactions.
-- Every statement is CREATE OR REPLACE, so the file can be rerun safely.
-- Plain-English definitions, refresh needs and caveats: metrics_documentation.md.
--
-- Design (decision D5): each KPI is defined ONCE, as a table macro with optional filters.
--   fn_*(p_from, p_to, p_country)   p_from / p_to: inclusive DATEs on the invoice date
--                                   p_country: one country name, or NULL for all
--   The five kpi_* views at the bottom call the macros with no filters; the dashboard
--   calls the same macros with filters, so there is one code path. Ratio metrics are never
--   built from pre-summed monthly numbers: the macros aggregate from the grain views.
-- Country rules (decision M8): revenue, AOV and products filter on the INVOICE's country;
--   retention and customer revenue filter on the customer's FIRST-SALE-INVOICE country.
-- Scope rules: "merchandise" = sale and cancellation lines of codes that are not
--   non-product (staging's is_non_product, evaluated on effective_stock_code, so the R7
--   override line counts as 22502). Duplicates stay in (R1). No inferred matching of
--   cancellations to sales (R4); cancellations are booked in the month they were issued.
-- Money columns are unrounded DOUBLEs; round only for display.


-- ---------------------------------------------------------------- grain views
-- Bounds of the data, used to recognise the partial final month (data ends 2011-12-09).
CREATE OR REPLACE VIEW v_data_bounds AS
SELECT CAST(MIN(invoice_ts) AS DATE)                              AS min_date,
       CAST(MAX(invoice_ts) AS DATE)                              AS max_date,
       CAST(date_trunc('month', MAX(invoice_ts)) AS DATE)         AS last_month,
       CAST(MAX(invoice_ts) AS DATE) < CAST(last_day(MAX(invoice_ts)) AS DATE) AS last_month_is_partial
FROM stg_transactions;


-- Every line that can carry revenue: sales, cancellations and bad-debt adjustments.
-- Zero-price and stock-adjustment lines are 0 and are left out (staging reconciles them).
CREATE OR REPLACE VIEW v_revenue_lines AS
SELECT source_row, invoice_no, invoice_ts, CAST(invoice_ts AS DATE) AS invoice_date,
       invoice_month, country, customer_id, line_type, is_non_product,
       effective_stock_code, line_amount
FROM stg_transactions
WHERE line_type IN ('sale', 'cancellation', 'bad_debt_adjustment');


-- The ONE definition of "merchandise": sale and cancellation lines whose effective code is not
-- non-product. Customer revenue, top products and the country table all read this view, so
-- they cannot drift apart. (fn_monthly_revenue reads v_revenue_lines instead, because it also
-- reports the non-product lines as other_charges.)
CREATE OR REPLACE VIEW v_merchandise_lines AS
SELECT * FROM v_revenue_lines
WHERE line_type IN ('sale', 'cancellation') AND NOT is_non_product;


-- Order grain: one row per non-cancelled invoice with merchandise sale lines. order_value
-- is GROSS order value (decision M4): cancellation invoices are not orders. Staging found
-- 43 invoices spanning two timestamps one minute apart, so the invoice takes its MIN
-- timestamp; one customer, country and month per invoice is enforced in chk_metrics.
CREATE OR REPLACE VIEW v_order AS
SELECT invoice_no,
       MIN(invoice_ts)                    AS invoice_ts,
       CAST(MIN(invoice_ts) AS DATE)      AS invoice_date,
       MIN(invoice_month)                 AS invoice_month,
       MIN(country)                       AS country,
       MIN(customer_id)                   AS customer_id,
       SUM(line_amount)                   AS order_value
FROM stg_transactions
WHERE line_type = 'sale' AND NOT is_non_product
GROUP BY invoice_no;


-- Customer-month activity: customers with at least one merchandise sale in the month.
-- A cancellation is not a purchase (decision M5). Customers without an id are excluded.
CREATE OR REPLACE VIEW v_customer_month AS
SELECT customer_id, invoice_month,
       COUNT(DISTINCT invoice_no) AS orders,
       SUM(line_amount)           AS gross_sales
FROM stg_transactions
WHERE has_customer AND line_type = 'sale' AND NOT is_non_product
GROUP BY customer_id, invoice_month;


-- One country per customer (decision M8): the country of their first SALE invoice, or, for
-- a customer with no sale, of their first in-scope line (a cancellation). Ties on time are
-- broken by invoice number, then source row, so the choice is deterministic.
CREATE OR REPLACE VIEW v_customer_country AS
SELECT customer_id, country AS customer_country
FROM stg_transactions
WHERE has_customer AND in_revenue_scope
QUALIFY ROW_NUMBER() OVER (PARTITION BY customer_id
                           ORDER BY line_type = 'sale' DESC, invoice_ts, invoice_no, source_row) = 1;


-- Display description per product (decision M10): the most frequent non-null description of
-- the effective code, ties broken by the most recent use, then alphabetically. Codes with
-- no description at all are handled by the caller (it falls back to the code itself).
CREATE OR REPLACE VIEW v_product_description AS
SELECT effective_stock_code, description AS display_description
FROM (SELECT effective_stock_code, description,
             ROW_NUMBER() OVER (PARTITION BY effective_stock_code
                                ORDER BY COUNT(*) DESC, MAX(invoice_ts) DESC, description) AS rn
      FROM stg_transactions
      WHERE description IS NOT NULL
      GROUP BY effective_stock_code, description)
WHERE rn = 1;


-- ---------------------------------------------------------------- KPI 1: monthly revenue
-- Per month: gross merchandise sales, merchandise cancellations (negative), net revenue
-- (the headline: gross + cancellations), and other_charges: every non-product line
-- (postage, fees, manual entries, discounts, bank charges, gift vouchers, bad-debt
-- adjustments), so nothing silently disappears. net_revenue + other_charges is the sum of
-- every line's quantity x price, which chk_metrics reconciles to the whole file.
CREATE OR REPLACE MACRO fn_monthly_revenue(p_from := NULL, p_to := NULL, p_country := NULL) AS TABLE
SELECT invoice_month AS month,
       COALESCE(SUM(line_amount) FILTER (WHERE line_type = 'sale' AND NOT is_non_product), 0)         AS gross_sales,
       COALESCE(SUM(line_amount) FILTER (WHERE line_type = 'cancellation' AND NOT is_non_product), 0) AS cancellations,
       COALESCE(SUM(line_amount) FILTER (WHERE line_type IN ('sale', 'cancellation') AND NOT is_non_product), 0) AS net_revenue,
       COALESCE(SUM(line_amount) FILTER (WHERE is_non_product), 0)                                     AS other_charges
FROM v_revenue_lines
WHERE (p_from IS NULL OR invoice_date >= p_from)
  AND (p_to IS NULL OR invoice_date <= p_to)
  AND (p_country IS NULL OR country = p_country)
GROUP BY invoice_month
ORDER BY invoice_month;


-- ---------------------------------------------------------------- KPI 2: customer retention
-- Month-over-month (decision M5): of the customers with a merchandise purchase in month M,
-- the share who also purchased in month M+1. Whole calendar months; customers are filtered
-- by their customer country. A month M appears only if M+1 exists in the data and lies
-- inside the selected range (decision M6). next_month_is_partial flags M+1 = the final,
-- incomplete month (Nov -> Dec 2011), whose rate is understated.
CREATE OR REPLACE MACRO fn_retention(p_from := NULL, p_to := NULL, p_country := NULL) AS TABLE
WITH cm AS (
    SELECT a.customer_id, a.invoice_month
    FROM v_customer_month a
    JOIN v_customer_country c USING (customer_id)
    WHERE p_country IS NULL OR c.customer_country = p_country
),
per_month AS (
    SELECT a.invoice_month AS month,
           COUNT(*)                AS active_customers,
           COUNT(b.customer_id)    AS retained_customers
    FROM cm a
    LEFT JOIN cm b ON b.customer_id = a.customer_id
                  AND b.invoice_month = CAST(a.invoice_month + INTERVAL 1 MONTH AS DATE)
    GROUP BY a.invoice_month
)
SELECT p.month,
       CAST(p.month + INTERVAL 1 MONTH AS DATE)                         AS next_month,
       p.active_customers,
       p.retained_customers,
       p.retained_customers * 1.0 / p.active_customers                  AS retention_rate,
       (CAST(p.month + INTERVAL 1 MONTH AS DATE) = d.last_month
        AND d.last_month_is_partial)                                    AS next_month_is_partial
FROM per_month p, v_data_bounds d
WHERE p.month < d.last_month
  AND (p_from IS NULL OR p.month >= CAST(date_trunc('month', CAST(p_from AS DATE)) AS DATE))
  AND (p_to IS NULL OR CAST(p.month + INTERVAL 1 MONTH AS DATE) <= CAST(date_trunc('month', CAST(p_to AS DATE)) AS DATE))
ORDER BY p.month;

-- Tile value: retention pooled over the months shown (retained / at risk, summed first, not an
-- average of monthly rates), excluding the partial-month point.
CREATE OR REPLACE MACRO fn_retention_tile(p_from := NULL, p_to := NULL, p_country := NULL) AS TABLE
SELECT SUM(retained_customers) * 1.0 / NULLIF(SUM(active_customers), 0)   AS pooled_retention_rate,
       COUNT(*)                                                          AS months_included,
       SUM(active_customers)                                             AS customers_at_risk,
       SUM(retained_customers)                                           AS customers_retained,
       (SELECT COUNT(*) FROM fn_retention(p_from, p_to, p_country)
        WHERE next_month_is_partial)                                     AS months_excluded_as_partial
FROM fn_retention(p_from, p_to, p_country)
WHERE NOT next_month_is_partial;


-- ---------------------------------------------------------------- KPI 3: average order value
-- Gross order value per non-cancelled invoice with merchandise sales (decision M4). Mean and
-- median are both reported (decision R3): the mean is pulled up by a few giant orders.
CREATE OR REPLACE MACRO fn_aov(p_from := NULL, p_to := NULL, p_country := NULL) AS TABLE
SELECT invoice_month AS month,
       COUNT(*)              AS orders,
       SUM(order_value)      AS order_value_total,
       AVG(order_value)      AS mean_order_value,
       MEDIAN(order_value)   AS median_order_value
FROM v_order
WHERE (p_from IS NULL OR invoice_date >= p_from)
  AND (p_to IS NULL OR invoice_date <= p_to)
  AND (p_country IS NULL OR country = p_country)
GROUP BY invoice_month
ORDER BY invoice_month;

-- Tile value: computed from the order grain over the whole selection (a mean or median of
-- monthly values would be wrong).
CREATE OR REPLACE MACRO fn_aov_tile(p_from := NULL, p_to := NULL, p_country := NULL) AS TABLE
SELECT COUNT(*)              AS orders,
       AVG(order_value)      AS mean_order_value,
       MEDIAN(order_value)   AS median_order_value
FROM v_order
WHERE (p_from IS NULL OR invoice_date >= p_from)
  AND (p_to IS NULL OR invoice_date <= p_to)
  AND (p_country IS NULL OR country = p_country);


-- ---------------------------------------------------------------- KPI 4: observed customer revenue
-- Net merchandise revenue observed per customer inside the selected range (a CLV proxy: the
-- window is about one year and history before Dec 2010 is invisible). Built from the revenue
-- aggregate with a LEFT JOIN to the country lookup, so no customer can vanish from the sum
-- (decision M9). Customers whose only lines are cancellations stay in with negative revenue;
-- has_sale_in_range says whether the customer has a sale inside the selection.
CREATE OR REPLACE MACRO fn_customer_revenue(p_from := NULL, p_to := NULL, p_country := NULL) AS TABLE
WITH agg AS (
    SELECT customer_id,
           SUM(line_amount)                                                AS net_revenue,
           COALESCE(SUM(line_amount) FILTER (WHERE line_type = 'sale'), 0)         AS gross_sales,
           COALESCE(SUM(line_amount) FILTER (WHERE line_type = 'cancellation'), 0) AS cancellations,
           COUNT(DISTINCT invoice_no) FILTER (WHERE line_type = 'sale')    AS orders,
           COUNT(*) FILTER (WHERE line_type = 'sale') > 0                  AS has_sale_in_range,
           MIN(invoice_date)                                               AS first_invoice_date,
           MAX(invoice_date)                                               AS last_invoice_date
    FROM v_merchandise_lines
    WHERE customer_id IS NOT NULL
      AND (p_from IS NULL OR invoice_date >= p_from)
      AND (p_to IS NULL OR invoice_date <= p_to)
    GROUP BY customer_id
)
SELECT a.customer_id, c.customer_country, a.net_revenue, a.gross_sales, a.cancellations,
       a.orders, a.has_sale_in_range, a.first_invoice_date, a.last_invoice_date
FROM agg a
LEFT JOIN v_customer_country c USING (customer_id)
WHERE p_country IS NULL OR c.customer_country = p_country
ORDER BY a.net_revenue DESC, a.customer_id;

CREATE OR REPLACE MACRO fn_customer_revenue_tile(p_from := NULL, p_to := NULL, p_country := NULL) AS TABLE
SELECT COUNT(*)                                               AS customers,
       SUM(net_revenue)                                       AS total_net_revenue,
       AVG(net_revenue)                                       AS mean_revenue_per_customer,
       MEDIAN(net_revenue)                                    AS median_revenue_per_customer,
       COUNT(*) FILTER (WHERE NOT has_sale_in_range)          AS customers_without_a_sale_in_range
FROM fn_customer_revenue(p_from, p_to, p_country);


-- ---------------------------------------------------------------- KPI 5: top products by revenue
-- Net merchandise revenue (sales + cancellations) per effective StockCode, ranked. Uses
-- effective_stock_code, so the R7-corrected line counts for 22502, not for the non-product
-- code M. Description: see v_product_description; falls back to the code. Revenue only
-- (no unit measures: the corrected line carries quantity -1, not -60).
CREATE OR REPLACE MACRO fn_top_products(p_from := NULL, p_to := NULL, p_country := NULL) AS TABLE
WITH p AS (
    SELECT effective_stock_code,
           SUM(line_amount)                                                        AS net_revenue,
           COALESCE(SUM(line_amount) FILTER (WHERE line_type = 'sale'), 0)         AS gross_sales,
           COALESCE(SUM(line_amount) FILTER (WHERE line_type = 'cancellation'), 0) AS cancellations
    FROM v_merchandise_lines
    WHERE (p_from IS NULL OR invoice_date >= p_from)
      AND (p_to IS NULL OR invoice_date <= p_to)
      AND (p_country IS NULL OR country = p_country)
    GROUP BY effective_stock_code
)
SELECT RANK() OVER (ORDER BY p.net_revenue DESC)                  AS revenue_rank,
       p.effective_stock_code                                     AS stock_code,
       COALESCE(d.display_description, p.effective_stock_code)    AS description,
       p.net_revenue, p.gross_sales, p.cancellations,
       p.net_revenue / SUM(p.net_revenue) OVER ()                 AS share_of_net_revenue
FROM p
LEFT JOIN v_product_description d USING (effective_stock_code)
ORDER BY p.net_revenue DESC, p.effective_stock_code;


-- ---------------------------------------------------------------- geographic breakdown (dashboard table)
-- Net merchandise revenue by INVOICE country over the selected dates (no country parameter: the
-- table shows every country). Same scope and rules as fn_monthly_revenue, so the rows add up to
-- its total (checked in chk_metrics). orders = AOV orders, from the same order grain.
CREATE OR REPLACE MACRO fn_revenue_by_country(p_from := NULL, p_to := NULL) AS TABLE
WITH r AS (
    SELECT country,
           COALESCE(SUM(line_amount) FILTER (WHERE line_type = 'sale'), 0)         AS gross_sales,
           COALESCE(SUM(line_amount) FILTER (WHERE line_type = 'cancellation'), 0) AS cancellations,
           SUM(line_amount)                                                        AS net_revenue
    FROM v_merchandise_lines
    WHERE (p_from IS NULL OR invoice_date >= p_from)
      AND (p_to IS NULL OR invoice_date <= p_to)
    GROUP BY country
),
o AS (
    SELECT country, COUNT(*) AS orders
    FROM v_order
    WHERE (p_from IS NULL OR invoice_date >= p_from)
      AND (p_to IS NULL OR invoice_date <= p_to)
    GROUP BY country
)
SELECT r.country, r.gross_sales, r.cancellations, r.net_revenue,
       COALESCE(o.orders, 0)                       AS orders,
       r.net_revenue / SUM(r.net_revenue) OVER ()  AS share_of_net_revenue
FROM r LEFT JOIN o USING (country)
ORDER BY r.net_revenue DESC, r.country;


-- ---------------------------------------------------------------- the five KPI views
CREATE OR REPLACE VIEW kpi_monthly_revenue   AS SELECT * FROM fn_monthly_revenue();
CREATE OR REPLACE VIEW kpi_customer_retention AS SELECT * FROM fn_retention();
CREATE OR REPLACE VIEW kpi_aov               AS SELECT * FROM fn_aov();
CREATE OR REPLACE VIEW kpi_customer_revenue  AS SELECT * FROM fn_customer_revenue();
CREATE OR REPLACE VIEW kpi_top_products      AS SELECT * FROM fn_top_products();


-- ---------------------------------------------------------------- metric checks
-- Same contract as chk_results: pipeline.py fails the run on any 'fail' row with violations
-- > 0 or NULL (a NULL is coerced to 1 here as well, so it can never read as a pass).
CREATE OR REPLACE VIEW chk_metrics AS
-- Monthly revenue + other charges must equal the sum of quantity x price over EVERY line
-- (stock adjustments and zero-price lines are 0; a non-zero unmarked_return would break this).
SELECT 'metric_revenue_reconciles_to_all_lines' AS check_name, 'fail' AS severity,
       COALESCE(CASE WHEN ABS((SELECT SUM(net_revenue + other_charges) FROM kpi_monthly_revenue)
                            - (SELECT SUM(line_amount) FROM stg_transactions)) < 0.01 THEN 0 ELSE 1 END, 1) AS violations
UNION ALL
-- Customer revenue must equal merchandise net revenue of lines that have a customer.
SELECT 'metric_customer_revenue_reconciles', 'fail',
       COALESCE(CASE WHEN ABS((SELECT SUM(net_revenue) FROM kpi_customer_revenue)
                            - (SELECT SUM(line_amount) FROM v_merchandise_lines
                               WHERE customer_id IS NOT NULL)) < 0.01 THEN 0 ELSE 1 END, 1)
UNION ALL
-- Product revenue must add up to merchandise net revenue.
SELECT 'metric_top_products_reconcile', 'fail',
       COALESCE(CASE WHEN ABS((SELECT SUM(net_revenue) FROM kpi_top_products)
                            - (SELECT SUM(net_revenue) FROM kpi_monthly_revenue)) < 0.01 THEN 0 ELSE 1 END, 1)
UNION ALL
SELECT 'metric_customer_without_country', 'fail',
       (SELECT COUNT(*) FROM kpi_customer_revenue WHERE customer_country IS NULL)
UNION ALL
-- Order-level KPIs assume one customer and one country per invoice.
SELECT 'metric_order_grain_single_valued', 'fail', COUNT(*) FROM (
    SELECT invoice_no FROM stg_transactions
    WHERE line_type = 'sale' AND NOT is_non_product
    GROUP BY invoice_no
    HAVING COUNT(DISTINCT country) > 1 OR COUNT(DISTINCT COALESCE(customer_id, '')) > 1
        OR COUNT(DISTINCT invoice_month) > 1)
UNION ALL
SELECT 'metric_orders_match_invoices', 'fail',
       ABS((SELECT COUNT(*) FROM v_order)
         - (SELECT COUNT(DISTINCT invoice_no) FROM stg_transactions
            WHERE line_type = 'sale' AND NOT is_non_product))
UNION ALL
SELECT 'metric_retention_rate_in_bounds', 'fail',
       (SELECT COUNT(*) FROM kpi_customer_retention
        WHERE retention_rate IS NULL OR retention_rate < 0 OR retention_rate > 1
           OR retained_customers > active_customers)
UNION ALL
-- The country table must add up to merchandise net revenue (and to the AOV order count).
SELECT 'metric_country_revenue_reconciles', 'fail',
       COALESCE(CASE WHEN ABS((SELECT SUM(net_revenue) FROM fn_revenue_by_country())
                            - (SELECT SUM(net_revenue) FROM kpi_monthly_revenue)) < 0.01
                      AND (SELECT SUM(orders) FROM fn_revenue_by_country())
                        = (SELECT COUNT(*) FROM v_order) THEN 0 ELSE 1 END, 1)
UNION ALL
-- Informational: how many retention points are flagged partial (expected 1: Nov -> Dec 2011).
SELECT 'metric_retention_partial_months_flagged', 'warn',
       (SELECT COUNT(*) FROM kpi_customer_retention WHERE next_month_is_partial);
