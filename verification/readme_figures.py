"""Every figure quoted in README.md and metrics_documentation.md, computed by query.

Rule (decision log P2): a number is not quoted unless it appears in
verification/readme_figures_output.txt, which this script writes from the built database.

    python verification/readme_figures.py       # after `python pipeline.py`
"""
from pathlib import Path

import duckdb
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(__file__).with_name("readme_figures_output.txt")
con = duckdb.connect(str(ROOT / "data" / "retail.duckdb"), read_only=True)
pd.set_option("display.width", 220)
pd.set_option("display.max_columns", None)
lines: list[str] = []


def show(title: str, sql: str, digits: int = 4) -> pd.DataFrame:
    df = con.execute(sql).df()
    rounded = df.apply(lambda c: c.round(digits) if pd.api.types.is_float_dtype(c) else c)
    block = f"\n=== {title} ===\n{rounded.to_string(index=False)}"
    print(block)
    lines.append(block)
    return df


# ---------------------------------------------------------------- the five tile values
show("T1 monthly revenue, whole period (GBP)", """
SELECT SUM(gross_sales) AS gross_sales, SUM(cancellations) AS cancellations,
       SUM(net_revenue) AS net_revenue, SUM(other_charges) AS other_charges,
       SUM(net_revenue + other_charges) AS all_lines_total
FROM kpi_monthly_revenue""", 2)
show("T2 retention tile (pooled, partial month excluded)", "SELECT * FROM fn_retention_tile()")
show("T2b monthly retention range and the partial point", """
SELECT MIN(retention_rate) FILTER (WHERE NOT next_month_is_partial) AS min_rate,
       MAX(retention_rate) FILTER (WHERE NOT next_month_is_partial) AS max_rate,
       MAX(retention_rate) FILTER (WHERE next_month_is_partial)     AS partial_nov_to_dec_rate
FROM kpi_customer_retention""")
show("T3 AOV tile", "SELECT * FROM fn_aov_tile()")
show("T4 customer revenue tile", "SELECT * FROM fn_customer_revenue_tile()", 2)
show("T5 top product", "SELECT stock_code, description, net_revenue, share_of_net_revenue "
                       "FROM kpi_top_products LIMIT 1", 4)

# ---------------------------------------------------------------- P2: percentages
show("P2a duplicate sensitivity (merchandise net revenue, after the R7 override)",
     "SELECT * FROM summary_duplicate_sensitivity", 3)
show("P2b the R7 override as a share of merchandise net revenue", """
WITH m AS (SELECT SUM(net_revenue) AS net_after FROM kpi_monthly_revenue)
SELECT 38970.00 AS override_amount, net_after, net_after + 38970.00 AS net_before,
       100.0 * 38970.00 / (net_after + 38970.00) AS pct_of_net_before_override,
       100.0 * 38970.00 / net_after              AS pct_of_net_after_override
FROM m""", 3)
show("P2c the 9 unverified amount-matched candidates (R4): total and share of merchandise net revenue", """
WITH c AS (SELECT source_row, customer_id, invoice_ts, line_amount
           FROM stg_transactions
           WHERE line_type = 'cancellation' AND is_non_product
             AND ABS(line_amount) > 1000 AND customer_id IS NOT NULL),
     m AS (SELECT c.*,
             (SELECT COUNT(*) FROM stg_transactions s
              WHERE s.customer_id = c.customer_id AND s.line_type = 'sale'
                AND s.invoice_ts <= c.invoice_ts
                AND ABS(s.line_amount - ABS(c.line_amount)) < 0.005) AS matching_sale_lines,
             (SELECT COUNT(*) FROM (SELECT s.invoice_no, SUM(s.line_amount) AS tot FROM stg_transactions s
                                    WHERE s.customer_id = c.customer_id AND s.line_type = 'sale'
                                      AND s.invoice_ts <= c.invoice_ts GROUP BY 1)
              WHERE ABS(tot - ABS(c.line_amount)) < 0.005) AS matching_sale_invoices
           FROM c),
     net AS (SELECT SUM(net_revenue) AS merch_net FROM kpi_monthly_revenue)
SELECT COUNT(*) FILTER (WHERE matching_sale_lines > 0 OR matching_sale_invoices > 0)               AS candidates,
       SUM(ABS(line_amount)) FILTER (WHERE matching_sale_lines > 0 OR matching_sale_invoices > 0)  AS candidates_total_abs,
       100.0 * SUM(ABS(line_amount)) FILTER (WHERE matching_sale_lines > 0 OR matching_sale_invoices > 0)
             / ANY_VALUE(merch_net)                                                                AS pct_of_merch_net,
       COUNT(*)                                                                                    AS all_nonproduct_credits_over_1000_with_customer,
       SUM(ABS(line_amount))                                                                       AS all_total_abs
FROM m, net""", 3)
show("P2d customer-less share of sales (CLV caveat, decision R8)", """
SELECT 100.0 * SUM(line_amount) FILTER (WHERE line_type = 'sale' AND customer_id IS NULL)
             / SUM(line_amount) FILTER (WHERE line_type = 'sale')                               AS pct_of_gross_sales_no_customer,
       100.0 * SUM(line_amount) FILTER (WHERE line_type = 'sale' AND NOT is_non_product AND customer_id IS NULL)
             / SUM(line_amount) FILTER (WHERE line_type = 'sale' AND NOT is_non_product)        AS pct_of_merch_gross_sales_no_customer
FROM stg_transactions""", 2)
show("P2e rows without a customer id", """
SELECT COUNT(*) FILTER (WHERE NOT has_customer) AS rows_without_customer, COUNT(*) AS rows,
       100.0 * COUNT(*) FILTER (WHERE NOT has_customer) / COUNT(*) AS pct_of_rows
FROM stg_transactions""", 2)
show("P2f customers in the data vs customers in the customer-revenue KPI", """
SELECT (SELECT COUNT(DISTINCT customer_id) FROM stg_transactions WHERE has_customer) AS customers_in_data,
       (SELECT COUNT(*) FROM kpi_customer_revenue)                                   AS customers_in_kpi,
       (SELECT COUNT(DISTINCT customer_id) FROM stg_transactions WHERE has_customer
          AND customer_id NOT IN (SELECT customer_id FROM kpi_customer_revenue))      AS customers_with_no_merchandise_line""", 2)
show("P2f-detail: what those customers' lines are", """
SELECT line_type, is_non_product, COUNT(*) AS lines, COUNT(DISTINCT customer_id) AS customers
FROM stg_transactions
WHERE has_customer AND customer_id NOT IN (SELECT customer_id FROM kpi_customer_revenue)
GROUP BY ALL ORDER BY lines DESC""", 2)

# ---------------------------------------------------------------- P1: AOV outlier effect by month
show("P1 AOV per month with and without the two giant fully reversed invoices (581483, 541431)", """
WITH o AS (SELECT invoice_month AS month, invoice_no, order_value FROM v_order),
     m AS (SELECT month, COUNT(*) AS orders, AVG(order_value) AS mean_all,
                  MEDIAN(order_value) AS median_all,
                  AVG(order_value) FILTER (WHERE invoice_no NOT IN ('581483', '541431')) AS mean_excl,
                  COUNT(*) FILTER (WHERE invoice_no IN ('581483', '541431'))             AS giant_orders_in_month
           FROM o GROUP BY month)
SELECT month, orders, giant_orders_in_month, mean_all, mean_excl,
       100.0 * (mean_excl - mean_all) / mean_all AS pct_change_if_excluded, median_all
FROM m ORDER BY month""", 2)
show("P1b overall (all months)", """
WITH o AS (SELECT invoice_no, order_value FROM v_order)
SELECT AVG(order_value) AS mean_all,
       AVG(order_value) FILTER (WHERE invoice_no NOT IN ('581483', '541431')) AS mean_excl,
       100.0 * (AVG(order_value) FILTER (WHERE invoice_no NOT IN ('581483', '541431')) - AVG(order_value))
             / AVG(order_value) AS pct_change_if_excluded,
       MEDIAN(order_value) AS median_all,
       MEDIAN(order_value) FILTER (WHERE invoice_no NOT IN ('581483', '541431')) AS median_excl
FROM o""", 2)
show("P1c the two giant orders", """
SELECT invoice_no, invoice_date, country, customer_id, order_value
FROM v_order WHERE invoice_no IN ('581483', '541431') ORDER BY order_value DESC""", 2)


# ---------------------------------------------------------------- amounts quoted in decisions R4 / R5
show("P2g non-product judgment calls and the DCGS codes (decision R5), GBP", """
SELECT CASE WHEN effective_stock_code LIKE 'GIFT\\_%' ESCAPE '\\' THEN 'GIFT_* vouchers'
            WHEN effective_stock_code = 'PADS'                      THEN 'PADS'
            WHEN effective_stock_code LIKE 'DCGS%'                  THEN 'DCGS* (kept as merchandise)' END AS group_name,
       COUNT(DISTINCT effective_stock_code) AS codes, COUNT(*) AS lines, SUM(line_amount) AS total_amount
FROM stg_transactions
WHERE (effective_stock_code LIKE 'GIFT\\_%' ESCAPE '\\' OR effective_stock_code = 'PADS'
       OR effective_stock_code LIKE 'DCGS%')
GROUP BY ALL ORDER BY group_name""", 2)
show("P2h the 9 candidates by customer (how concentrated they are)", """
WITH c AS (SELECT customer_id, invoice_ts, line_amount FROM stg_transactions
           WHERE line_type = 'cancellation' AND is_non_product AND ABS(line_amount) > 1000
             AND customer_id IS NOT NULL),
     m AS (SELECT c.*,
             (SELECT COUNT(*) FROM stg_transactions s WHERE s.customer_id = c.customer_id AND s.line_type = 'sale'
                AND s.invoice_ts <= c.invoice_ts AND ABS(s.line_amount - ABS(c.line_amount)) < 0.005) AS ml,
             (SELECT COUNT(*) FROM (SELECT s.invoice_no, SUM(s.line_amount) AS tot FROM stg_transactions s
                                    WHERE s.customer_id = c.customer_id AND s.line_type = 'sale'
                                      AND s.invoice_ts <= c.invoice_ts GROUP BY 1)
              WHERE ABS(tot - ABS(c.line_amount)) < 0.005) AS mi
           FROM c)
SELECT customer_id, COUNT(*) AS candidate_lines, SUM(ABS(line_amount)) AS total_abs
FROM m WHERE ml > 0 OR mi > 0 GROUP BY customer_id ORDER BY candidate_lines DESC, customer_id""", 2)

show("P3 revenue by country: share of merchandise net revenue (the dashboard table's Share column)", """
SELECT country, net_revenue, share_of_net_revenue FROM fn_revenue_by_country() ORDER BY net_revenue DESC LIMIT 3""", 4)

OUT.write_text("Every figure quoted in README.md and metrics_documentation.md comes from this file.\n"
               + "\n".join(lines).rstrip() + "\n", encoding="utf-8")
print(f"\n(written to {OUT.name})")
