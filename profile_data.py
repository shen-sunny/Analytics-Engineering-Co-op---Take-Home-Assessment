"""Step 0b: read-only profiling of the cached Parquet. Prints numbers; fixes nothing.

Run:  python profile_data.py
Writes the same output to profiling_output.txt so every README number is traceable.

staging.sql does not exist yet, so the classification logic from the plan (line_type
precedence, non-product list, duplicate window) is restated inline in the `t` and `d`
views below. Keep them in sync with staging.sql once it is written.
"""
from pathlib import Path

import argparse

import duckdb
import pandas as pd

parser = argparse.ArgumentParser(description="Read-only profiling of the retail data.")
parser.add_argument("--from-staging", action="store_true",
                    help="run the same queries against stg_transactions in data/retail.duckdb "
                         "instead of the inline classification (used by regression_check.py)")
parser.add_argument("--out", help="output file (default: profiling_output.txt)")
args = parser.parse_args()

ROOT = Path(__file__).resolve().parent
PARQUET = ROOT / "data" / "cache" / "online_retail.parquet"
DB_PATH = ROOT / "data" / "retail.duckdb"
OUT = Path(args.out) if args.out else ROOT / "profiling_output.txt"

pd.set_option("display.width", 250)
pd.set_option("display.max_columns", None)
pd.set_option("display.max_colwidth", 38)

con = duckdb.connect()
con.execute(f"CREATE VIEW raw AS SELECT * FROM read_parquet('{PARQUET}')")

# Typed + classified view, mirroring the plan. Two layers so no alias shadows a column.
con.execute(r"""
CREATE VIEW t AS
WITH r AS (
    SELECT source_row,
           TRIM(InvoiceNo)                                          AS invoice_no,
           UPPER(TRIM(StockCode))                                   AS stock_code,
           NULLIF(TRIM(Description), '')                            AS description,
           Quantity                                                 AS qty,
           UnitPrice                                                AS price,
           InvoiceDate                                              AS invoice_ts,
           NULLIF(regexp_replace(TRIM(CustomerID), '\.0$', ''), '') AS customer_id,
           TRIM(Country)                                            AS country
    FROM raw
), f AS (
    SELECT *,
           qty * price                                              AS line_amount,
           CAST(date_trunc('month', invoice_ts) AS DATE)            AS invoice_month,
           (stock_code IN ('POST','DOT','C2','M','D','S','B','CRUK','AMAZONFEE',
                           'BANK CHARGES','PADS')
            OR starts_with(stock_code, 'GIFT_'))                    AS is_non_product,
           CASE WHEN starts_with(invoice_no, 'A') OR stock_code = 'B' THEN 'bad_debt_adjustment'
                WHEN starts_with(invoice_no, 'C')                     THEN 'cancellation'
                WHEN qty < 0 AND price > 0                            THEN 'unmarked_return'
                WHEN qty < 0                                          THEN 'stock_adjustment'
                WHEN price = 0                                        THEN 'zero_price'
                WHEN qty > 0 AND price > 0                            THEN 'sale'
                ELSE 'unclassified' END                               AS line_type
    FROM r
)
SELECT * FROM f
""")

# Exact duplicates across all 8 source columns; first occurrence is not flagged.
con.execute("""
CREATE VIEW d AS
SELECT *, ROW_NUMBER() OVER (
              PARTITION BY invoice_no, stock_code, description, qty, invoice_ts,
                           price, customer_id, country
              ORDER BY source_row) > 1 AS is_duplicate
FROM t
""")

if args.from_staging:
    # Same queries, different source: replace the three views with ones over the staging
    # tables built by pipeline.py. In `t`/`d`, stock_code is the EFFECTIVE code, so
    # product-level queries follow the R7 override; the raw code is kept as raw_stock_code.
    con.execute(f"ATTACH '{DB_PATH}' AS s (READ_ONLY)")
    con.execute("CREATE OR REPLACE VIEW raw AS SELECT * FROM s.raw_retail")
    _cols = """source_row, invoice_no, effective_stock_code AS stock_code,
               stock_code AS raw_stock_code, description, quantity AS qty, unit_price AS price,
               invoice_ts, customer_id, country, line_amount, invoice_month,
               is_non_product, line_type"""
    con.execute(f"CREATE OR REPLACE VIEW t AS SELECT {_cols} FROM s.stg_transactions")
    con.execute(f"CREATE OR REPLACE VIEW d AS SELECT {_cols}, is_duplicate FROM s.stg_transactions")

lines: list[str] = []


def show(title: str, sql: str, max_rows: int | None = None) -> None:
    df = con.execute(sql).df()
    body = df.to_string(index=False, max_rows=max_rows)
    block = f"\n=== {title} ===\n{body}"
    print(block)
    lines.append(block)


# ---------------------------------------------------------------- Q1
show("Q1  rows and date range", """
SELECT COUNT(*) AS rows,
       MIN(invoice_ts) AS min_invoice_ts,
       MAX(invoice_ts) AS max_invoice_ts,
       COUNT(DISTINCT invoice_no)  AS invoices,
       COUNT(DISTINCT customer_id) AS customers,
       COUNT(DISTINCT stock_code)  AS stock_codes
FROM t""")

# ---------------------------------------------------------------- Q2
show("Q2  null CustomerID: share of rows and of sales", """
SELECT COUNT(*) FILTER (WHERE customer_id IS NULL)                              AS null_cust_rows,
       ROUND(100.0 * COUNT(*) FILTER (WHERE customer_id IS NULL) / COUNT(*), 2) AS pct_of_rows,
       ROUND(SUM(line_amount) FILTER (WHERE line_type = 'sale'), 2)             AS gross_sales_all_sale_lines,
       ROUND(SUM(line_amount) FILTER (WHERE line_type = 'sale' AND customer_id IS NULL), 2) AS gross_sales_no_cust,
       ROUND(100.0 * SUM(line_amount) FILTER (WHERE line_type = 'sale' AND customer_id IS NULL)
             / SUM(line_amount) FILTER (WHERE line_type = 'sale'), 2)           AS pct_of_gross_sales
FROM t""")
show("Q2b same, merchandise only (non-product codes excluded)", """
SELECT ROUND(SUM(line_amount) FILTER (WHERE line_type = 'sale' AND NOT is_non_product), 2) AS gross_merch_sales,
       ROUND(SUM(line_amount) FILTER (WHERE line_type = 'sale' AND NOT is_non_product AND customer_id IS NULL), 2) AS gross_merch_no_cust,
       ROUND(100.0 * SUM(line_amount) FILTER (WHERE line_type = 'sale' AND NOT is_non_product AND customer_id IS NULL)
             / SUM(line_amount) FILTER (WHERE line_type = 'sale' AND NOT is_non_product), 2) AS pct_of_gross_merch_sales
FROM t""")

# ---------------------------------------------------------------- Q3
show("Q3  CustomerID format as loaded (raw column, before cleaning)", r"""
SELECT COUNT(*) FILTER (WHERE CustomerID IS NULL)                                          AS null_values,
       COUNT(*) FILTER (WHERE lower(CustomerID) IN ('nan','none','null','','<na>'))        AS literal_nan_like_strings,
       COUNT(*) FILTER (WHERE regexp_matches(CustomerID, '\.0$'))                          AS ends_with_dot_zero,
       COUNT(*) FILTER (WHERE CustomerID IS NOT NULL
                          AND NOT regexp_full_match(CustomerID, '[0-9]{5}'))               AS not_exactly_5_digits,
       MIN(CustomerID) AS min_id, MAX(CustomerID) AS max_id
FROM raw""")
show("Q3b sample of loaded CustomerID values", """
SELECT DISTINCT CustomerID FROM raw WHERE CustomerID IS NOT NULL ORDER BY CustomerID LIMIT 5""")

# ---------------------------------------------------------------- Q4
show("Q4  InvoiceNo first character", """
SELECT CASE WHEN regexp_matches(invoice_no, '^[0-9]') THEN '(digit)'
            ELSE UPPER(substr(invoice_no, 1, 1)) END AS first_char,
       COUNT(*) AS lines, COUNT(DISTINCT invoice_no) AS invoices
FROM t GROUP BY 1 ORDER BY lines DESC""")
show("Q4b InvoiceNo values not matching 6 digits / C+6 digits / A+6 digits", """
SELECT COUNT(*) AS lines_off_pattern
FROM t WHERE NOT regexp_full_match(invoice_no, '[0-9]{6}|[CA][0-9]{6}')""")

# ---------------------------------------------------------------- Q5
show("Q5  requested line counts", """
SELECT COUNT(*) FILTER (WHERE starts_with(invoice_no, 'C'))                                  AS c_invoice_lines,
       COUNT(*) FILTER (WHERE NOT starts_with(invoice_no, 'C') AND qty < 0 AND price > 0)    AS non_c_negqty_pos_price,
       COUNT(*) FILTER (WHERE price = 0)                                                     AS zero_price_lines,
       COUNT(*) FILTER (WHERE price < 0)                                                     AS negative_price_lines,
       COUNT(*) FILTER (WHERE starts_with(invoice_no, 'C') AND qty >= 0)                     AS c_lines_nonneg_qty,
       COUNT(*) FILTER (WHERE NOT starts_with(invoice_no, 'C') AND qty < 0)                  AS non_c_negqty_any_price,
       COUNT(*) FILTER (WHERE qty = 0)                                                       AS zero_qty_lines
FROM t""")
show("Q5b line_type distribution (plan's precedence order)", """
SELECT line_type, COUNT(*) AS lines, ROUND(SUM(line_amount), 2) AS total_amount,
       COUNT(*) FILTER (WHERE customer_id IS NULL) AS lines_no_customer
FROM t GROUP BY 1 ORDER BY lines DESC""")
show("Q5c negative-price lines (all)", """
SELECT source_row, invoice_no, stock_code, description, qty, price, line_type
FROM t WHERE price < 0 ORDER BY source_row""")

# ---------------------------------------------------------------- Q6
show("Q6  exact duplicate lines", """
SELECT COUNT(*) FILTER (WHERE is_duplicate)                                  AS duplicate_lines,
       ROUND(SUM(line_amount) FILTER (WHERE is_duplicate), 2)                AS duplicate_amount_all_lines,
       COUNT(*) FILTER (WHERE is_duplicate AND customer_id IS NULL)          AS duplicate_lines_no_customer
FROM d""")
show("Q6b duplicates by line_type", """
SELECT line_type, COUNT(*) AS duplicate_lines, ROUND(SUM(line_amount), 2) AS duplicate_amount
FROM d WHERE is_duplicate GROUP BY 1 ORDER BY duplicate_lines DESC""")
show("Q6c sensitivity: merchandise in-scope net revenue with vs without duplicates", """
SELECT ROUND(SUM(line_amount), 2)                                  AS net_with_duplicates,
       ROUND(SUM(line_amount) FILTER (WHERE NOT is_duplicate), 2)  AS net_without_duplicates,
       ROUND(100.0 * SUM(line_amount) FILTER (WHERE is_duplicate) / SUM(line_amount), 3) AS duplicate_share_pct
FROM d WHERE line_type IN ('sale', 'cancellation') AND NOT is_non_product""")

# ---------------------------------------------------------------- Q7
show("Q7  10 largest lines by absolute line_amount", """
SELECT source_row, invoice_no, stock_code, description, qty, price, line_amount, customer_id, line_type
FROM t ORDER BY ABS(line_amount) DESC, source_row LIMIT 10""")
show("Q7b lines with |qty| >= 10000", """
SELECT source_row, invoice_no, stock_code, description, qty, price, line_amount, customer_id, line_type
FROM t WHERE ABS(qty) >= 10000 ORDER BY ABS(qty) DESC, source_row""")
show("Q7c lines with |line_amount| >= 10000: count", """
SELECT COUNT(*) AS lines_abs_amount_ge_10000,
       COUNT(*) FILTER (WHERE customer_id IS NULL) AS of_which_no_customer
FROM t WHERE ABS(line_amount) >= 10000""")
show("Q7d reversal check: net per (customer, stock_code) for every big line with a customer", """
WITH big AS (SELECT DISTINCT customer_id, stock_code FROM t
             WHERE ABS(line_amount) >= 10000 AND customer_id IS NOT NULL)
SELECT b.customer_id, b.stock_code, COUNT(*) AS lines,
       SUM(t.qty) AS net_qty, ROUND(SUM(t.line_amount), 2) AS net_amount,
       COUNT(*) FILTER (WHERE t.qty > 0) AS pos_lines, COUNT(*) FILTER (WHERE t.qty < 0) AS neg_lines
FROM big b JOIN t ON t.customer_id = b.customer_id AND t.stock_code = b.stock_code
GROUP BY b.customer_id, b.stock_code ORDER BY ABS(net_amount) DESC, b.customer_id, b.stock_code""")

show("Q7e effect of the two fully reversed giant invoices (581483, 541431) on merchandise AOV", """
WITH o AS (SELECT invoice_no, SUM(line_amount) AS order_value
           FROM t WHERE line_type = 'sale' AND NOT is_non_product GROUP BY 1)
SELECT COUNT(*)                                                                    AS invoices_with_merch_sales,
       ROUND(AVG(order_value), 2)                                                  AS mean_order_value,
       ROUND(MEDIAN(order_value), 2)                                               AS median_order_value,
       ROUND(AVG(order_value) FILTER (WHERE invoice_no NOT IN ('581483','541431')), 2) AS mean_excl_two_invoices,
       ROUND(100.0 * SUM(order_value) FILTER (WHERE invoice_no IN ('581483','541431'))
             / SUM(order_value), 2)                                                AS two_invoices_pct_of_gross_merch
FROM o""")

# ---------------------------------------------------------------- Q8
show("Q8  nonstandard stock codes: summary", """
SELECT COUNT(DISTINCT stock_code) AS nonstandard_codes,
       COUNT(DISTINCT stock_code) FILTER (WHERE is_non_product)     AS already_excluded,
       COUNT(DISTINCT stock_code) FILTER (WHERE NOT is_non_product) AS not_yet_excluded
FROM t WHERE NOT regexp_full_match(stock_code, '[0-9]{5}[A-Z]{0,2}')""")
show("Q8b nonstandard codes already excluded", """
SELECT stock_code, MIN(description) AS sample_description, COUNT(*) AS line_count,
       ROUND(SUM(line_amount), 2) AS total_amount
FROM t WHERE NOT regexp_full_match(stock_code, '[0-9]{5}[A-Z]{0,2}') AND is_non_product
GROUP BY stock_code ORDER BY line_count DESC, stock_code""")
show("Q8c nonstandard codes NOT yet excluded (top 40 by line count)", """
SELECT stock_code, MIN(description) AS sample_description, COUNT(*) AS line_count,
       ROUND(SUM(line_amount), 2) AS total_amount
FROM t WHERE NOT regexp_full_match(stock_code, '[0-9]{5}[A-Z]{0,2}') AND NOT is_non_product
GROUP BY stock_code ORDER BY line_count DESC, stock_code LIMIT 40""")
show("Q8d the Description quirk found in step 0: purely numeric / null descriptions", r"""
SELECT COUNT(*) FILTER (WHERE regexp_full_match(TRIM(Description), '[0-9]+(\.[0-9]+)?')) AS numeric_descriptions,
       COUNT(*) FILTER (WHERE Description IS NULL)                                       AS null_descriptions,
       COUNT(*) FILTER (WHERE TRIM(Description) = '')                                    AS blank_descriptions
FROM raw""")
show("Q8e sample rows with numeric descriptions", r"""
SELECT source_row, InvoiceNo, StockCode, Description, Quantity, UnitPrice
FROM raw WHERE regexp_full_match(TRIM(Description), '[0-9]+(\.[0-9]+)?') ORDER BY source_row LIMIT 8""")

# ---------------------------------------------------------------- Q9
show("Q9  StockCodes with more than one description", """
SELECT (SELECT COUNT(*) FROM (SELECT stock_code FROM t WHERE description IS NOT NULL
                              GROUP BY 1 HAVING COUNT(DISTINCT description) > 1))           AS codes_multi_description_raw,
       (SELECT COUNT(*) FROM (SELECT stock_code FROM t WHERE description IS NOT NULL
                              GROUP BY 1 HAVING COUNT(DISTINCT UPPER(description)) > 1))    AS codes_multi_description_ignoring_case,
       (SELECT COUNT(DISTINCT stock_code) FROM t)                                           AS total_stock_codes,
       (SELECT COUNT(DISTINCT TRIM(StockCode)) FROM raw)                                    AS distinct_stock_codes_before_upper""")
show("Q9b examples (most descriptions first)", """
SELECT stock_code, COUNT(DISTINCT description) AS n_descriptions, COUNT(*) AS lines
FROM t WHERE description IS NOT NULL GROUP BY 1 HAVING COUNT(DISTINCT description) > 1
ORDER BY n_descriptions DESC, lines DESC, stock_code LIMIT 8""")

show("Q9c lowercase StockCodes that UPPER() merges into another code", """
SELECT COUNT(*) FILTER (WHERE TRIM(StockCode) <> UPPER(TRIM(StockCode)))                    AS lines_with_lowercase_code,
       COUNT(DISTINCT TRIM(StockCode)) FILTER (WHERE TRIM(StockCode) <> UPPER(TRIM(StockCode))) AS lowercase_code_variants
FROM raw""")
show("Q9d sample: lowercase variant vs its uppercase counterpart", """
WITH v AS (SELECT TRIM(StockCode) AS code, UPPER(TRIM(StockCode)) AS up,
                  MIN(Description) AS descr, COUNT(*) AS n
           FROM raw GROUP BY 1, 2)
SELECT l.code AS lowercase_code, l.n AS lowercase_lines, l.descr AS lowercase_desc,
       u.code AS upper_code, u.n AS upper_lines, u.descr AS upper_desc
FROM v l LEFT JOIN v u ON u.code = l.up AND u.code <> l.code
WHERE l.code <> l.up ORDER BY l.n DESC, l.code LIMIT 8""")

# ---------------------------------------------------------------- Q10
show("Q10 invoices and customers spanning more than one value", """
SELECT
  (SELECT COUNT(*) FROM (SELECT invoice_no FROM t GROUP BY 1 HAVING COUNT(DISTINCT invoice_ts) > 1))      AS invoices_multi_timestamp,
  (SELECT COUNT(*) FROM (SELECT invoice_no FROM t WHERE customer_id IS NOT NULL
                         GROUP BY 1 HAVING COUNT(DISTINCT customer_id) > 1))                              AS invoices_multi_customer,
  (SELECT COUNT(*) FROM (SELECT invoice_no FROM t GROUP BY 1
                         HAVING COUNT(*) FILTER (WHERE customer_id IS NULL) > 0
                            AND COUNT(*) FILTER (WHERE customer_id IS NOT NULL) > 0))                     AS invoices_mixed_null_and_known_customer,
  (SELECT COUNT(*) FROM (SELECT invoice_no FROM t GROUP BY 1 HAVING COUNT(DISTINCT country) > 1))         AS invoices_multi_country,
  (SELECT COUNT(*) FROM (SELECT invoice_no FROM t GROUP BY 1 HAVING COUNT(DISTINCT invoice_month) > 1))   AS invoices_multi_month,
  (SELECT COUNT(*) FROM (SELECT customer_id FROM t WHERE customer_id IS NOT NULL
                         GROUP BY 1 HAVING COUNT(DISTINCT country) > 1))                                  AS customers_multi_country""")
show("Q10b largest timestamp spread within one invoice", """
SELECT MAX(spread_minutes) AS max_spread_minutes,
       COUNT(*) FILTER (WHERE spread_minutes > 0) AS invoices_with_spread
FROM (SELECT invoice_no, date_diff('minute', MIN(invoice_ts), MAX(invoice_ts)) AS spread_minutes
      FROM t GROUP BY 1)""")

# ================================================================ Round 2 follow-ups
# F1: where does 22502 rank in Top Products (net revenue by StockCode, merchandise only)?
show("F1  top 12 products by net merchandise revenue (sale + cancellation lines, non-product excluded)", """
WITH p AS (SELECT stock_code, MODE(description) AS common_description, SUM(line_amount) AS net_rev
           FROM t WHERE line_type IN ('sale', 'cancellation') AND NOT is_non_product GROUP BY 1)
SELECT RANK() OVER (ORDER BY net_rev DESC) AS rank, stock_code, common_description,
       ROUND(net_rev, 2) AS net_revenue
FROM p QUALIFY rank <= 12 ORDER BY rank""")
show("F1b rank of 22502 now vs if its 38,970.00 reversal (booked under M) were applied", """
WITH p AS (SELECT stock_code, SUM(line_amount) AS net_rev
           FROM t WHERE line_type IN ('sale', 'cancellation') AND NOT is_non_product GROUP BY 1),
     r AS (SELECT stock_code, net_rev,
                  CASE WHEN stock_code = '22502' THEN net_rev - 38970.00 ELSE net_rev END AS net_rev_if_reversed
           FROM p)
SELECT ROUND(MAX(net_rev) FILTER (WHERE stock_code = '22502'), 2) AS net_rev_22502_now,
       1 + COUNT(*) FILTER (WHERE net_rev > (SELECT net_rev FROM r WHERE stock_code = '22502')) AS rank_now,
       ROUND(MAX(net_rev_if_reversed) FILTER (WHERE stock_code = '22502'), 2) AS net_rev_22502_if_reversed,
       1 + COUNT(*) FILTER (WHERE stock_code <> '22502'
              AND net_rev > (SELECT net_rev_if_reversed FROM r WHERE stock_code = '22502')) AS rank_if_reversed,
       ROUND(100.0 * 38970.00 / (SELECT SUM(net_rev) FROM p), 3) AS reversal_pct_of_merch_net
FROM r""")

# F2: is the 22502 / M cross-code reversal a one-off or a pattern?
show("F2  C-invoice lines under a non-product code with |amount| > 1000, by code", """
SELECT stock_code, COUNT(*) AS lines, COUNT(*) FILTER (WHERE customer_id IS NULL) AS lines_no_customer,
       ROUND(SUM(line_amount), 2) AS total_amount
FROM t WHERE line_type = 'cancellation' AND is_non_product AND ABS(line_amount) > 1000
GROUP BY 1 ORDER BY lines DESC, stock_code""")
show("F2b of those lines WITH a customer: is there an earlier same-customer sale of matching amount?", """
WITH c AS (SELECT source_row, invoice_no, stock_code, customer_id, invoice_ts, line_amount
           FROM t WHERE line_type = 'cancellation' AND is_non_product
                    AND ABS(line_amount) > 1000 AND customer_id IS NOT NULL)
SELECT c.source_row, c.invoice_no, c.stock_code, c.customer_id, c.line_amount,
       (SELECT COUNT(*) FROM t s WHERE s.customer_id = c.customer_id AND s.line_type = 'sale'
          AND s.invoice_ts <= c.invoice_ts
          AND ABS(s.line_amount - ABS(c.line_amount)) < 0.005)              AS matching_sale_lines,
       (SELECT COUNT(*) FROM (SELECT s.invoice_no, SUM(s.line_amount) AS tot FROM t s
                              WHERE s.customer_id = c.customer_id AND s.line_type = 'sale'
                                AND s.invoice_ts <= c.invoice_ts GROUP BY 1)
        WHERE ABS(tot - ABS(c.line_amount)) < 0.005)                         AS matching_sale_invoices
FROM c ORDER BY ABS(c.line_amount) DESC, c.source_row""")
show("F2c same question, summary over all such lines", """
SELECT COUNT(*) AS lines_over_1000_nonproduct_cancel,
       COUNT(*) FILTER (WHERE customer_id IS NOT NULL) AS with_customer,
       COUNT(*) FILTER (WHERE customer_id IS NULL)     AS without_customer,
       ROUND(SUM(line_amount), 2)                      AS total_amount
FROM t WHERE line_type = 'cancellation' AND is_non_product AND ABS(line_amount) > 1000""")

# F3: does the zero_price class reconcile with the 2,515 price-0 lines?
show("F3  every price-0 line by line_type", """
SELECT line_type, COUNT(*) AS lines FROM t WHERE price = 0 GROUP BY 1 ORDER BY lines DESC""")
show("F3b reconciliation: price-0 lines vs classes", """
SELECT COUNT(*) FILTER (WHERE price = 0)                                       AS all_price_0_lines,
       COUNT(*) FILTER (WHERE line_type = 'stock_adjustment')                  AS stock_adjustment_class,
       COUNT(*) FILTER (WHERE line_type = 'zero_price')                        AS zero_price_class,
       COUNT(*) FILTER (WHERE price = 0 AND line_type NOT IN ('stock_adjustment', 'zero_price')) AS price_0_in_other_classes
FROM t""")

# F4: does UPPER(TRIM()) merge only variants that describe the same product?
show("F4  StockCode groups merged by UPPER(TRIM()): do the variants share a description?", """
WITH v AS (SELECT TRIM(StockCode) AS code, UPPER(TRIM(StockCode)) AS up,
                  NULLIF(UPPER(TRIM(Description)), '') AS d FROM raw),
     g AS (SELECT up, COUNT(DISTINCT code) AS n_var FROM v GROUP BY up HAVING COUNT(DISTINCT code) > 1),
     vd AS (SELECT DISTINCT up, code, d FROM v WHERE d IS NOT NULL),
     w AS (SELECT up, COUNT(DISTINCT code) AS n_with FROM vd GROUP BY up),
     c AS (SELECT up, MAX(nc) AS max_common
           FROM (SELECT up, d, COUNT(DISTINCT code) AS nc FROM vd GROUP BY up, d) GROUP BY up)
SELECT CASE WHEN COALESCE(w.n_with, 0) < g.n_var THEN 'C: some variant has no non-null description'
            WHEN c.max_common = g.n_var            THEN 'A: all variants share a description'
            ELSE                                        'B: variants share NO common description' END AS status,
       COUNT(*) AS groups, SUM(g.n_var) AS raw_variants, SUM(g.n_var - 1) AS codes_merged
FROM g LEFT JOIN w USING (up) LEFT JOIN c USING (up)
GROUP BY 1 ORDER BY 1""")
show("F4b groups that are NOT status A (B and C), with each variant's descriptions", """
WITH v AS (SELECT TRIM(StockCode) AS code, UPPER(TRIM(StockCode)) AS up,
                  NULLIF(UPPER(TRIM(Description)), '') AS d FROM raw),
     g AS (SELECT up, COUNT(DISTINCT code) AS n_var FROM v GROUP BY up HAVING COUNT(DISTINCT code) > 1),
     vd AS (SELECT DISTINCT up, code, d FROM v WHERE d IS NOT NULL),
     w AS (SELECT up, COUNT(DISTINCT code) AS n_with FROM vd GROUP BY up),
     c AS (SELECT up, MAX(nc) AS max_common
           FROM (SELECT up, d, COUNT(DISTINCT code) AS nc FROM vd GROUP BY up, d) GROUP BY up),
     lines AS (SELECT code, up, COUNT(*) AS n FROM v GROUP BY 1, 2)
SELECT g.up AS merged_code, g.n_var,
       (SELECT STRING_AGG(code || ' (' || n || ' lines)', ', ' ORDER BY code) FROM lines WHERE lines.up = g.up) AS variants,
       (SELECT STRING_AGG(DISTINCT d, ' | ' ORDER BY d) FROM vd WHERE vd.up = g.up) AS descriptions_seen
FROM g LEFT JOIN w USING (up) LEFT JOIN c USING (up)
WHERE COALESCE(w.n_with, 0) < g.n_var OR c.max_common < g.n_var
ORDER BY g.up LIMIT 25""")
show("F4c does TRIM alone merge anything? (distinct StockCodes at each normalization step)", """
SELECT COUNT(*) FILTER (WHERE StockCode <> TRIM(StockCode))   AS lines_with_padding_whitespace,
       COUNT(DISTINCT StockCode)                              AS distinct_codes_raw,
       COUNT(DISTINCT TRIM(StockCode))                        AS distinct_codes_trimmed,
       COUNT(DISTINCT UPPER(TRIM(StockCode)))                 AS distinct_codes_trimmed_upper
FROM raw""")

# ================================================================ Round 3: R7 override evidence
# G1: the candidate override. Cancellation C556445 (booked under M) vs the 22502 sale on 556444.
show("G1  both lines side by side (customer, amount, description, timing)", """
SELECT source_row, invoice_no, stock_code, description, qty, price, line_amount,
       customer_id, country, invoice_ts, line_type
FROM t WHERE source_row IN (222680, 222681) ORDER BY source_row""")
show("G1b evidence checks for the pair", """
WITH s AS (SELECT * FROM t WHERE source_row = 222680),
     c AS (SELECT * FROM t WHERE source_row = 222681)
SELECT s.customer_id = c.customer_id                     AS same_customer,
       s.country = c.country                             AS same_country,
       s.line_amount = -c.line_amount                    AS exact_amount_match,
       s.line_amount                                     AS sale_amount,
       c.line_amount                                     AS cancel_amount,
       date_diff('minute', s.invoice_ts, c.invoice_ts)   AS minutes_sale_to_cancel,
       s.stock_code                                      AS sale_code,
       c.stock_code                                      AS cancel_code,
       s.description <> c.description                    AS descriptions_differ,
       (SELECT COUNT(*) FROM t WHERE invoice_no = s.invoice_no) AS lines_on_sale_invoice,
       (SELECT COUNT(*) FROM t WHERE invoice_no = c.invoice_no) AS lines_on_cancel_invoice
FROM s, c""")
show("G1c how unique is the amount 38,970.00 and the 22502 line for this customer?", """
SELECT (SELECT COUNT(*) FROM t WHERE ABS(line_amount) = 38970.00)                    AS lines_with_abs_amount_38970,
       (SELECT COUNT(*) FROM t WHERE ABS(line_amount) = 38970.00 AND qty > 0)        AS of_which_positive,
       (SELECT COUNT(*) FROM t WHERE customer_id = '15098')                          AS lines_for_customer_15098,
       (SELECT COUNT(*) FROM t WHERE customer_id = '15098' AND stock_code = '22502') AS customer_15098_lines_on_22502,
       (SELECT COUNT(*) FROM t WHERE stock_code = '22502' AND price > 600)           AS lines_on_22502_with_price_over_600""")

# G2: the 9 other amount-matched candidates (same definition as F2b), and their total.
show("G2  other amount-matched candidates (excluding C556445), with match type", """
WITH c AS (SELECT source_row, invoice_no, stock_code, customer_id, invoice_ts, line_amount
           FROM t WHERE line_type = 'cancellation' AND is_non_product
                    AND ABS(line_amount) > 1000 AND customer_id IS NOT NULL),
     m AS (SELECT c.*,
             (SELECT COUNT(*) FROM t s WHERE s.customer_id = c.customer_id AND s.line_type = 'sale'
                AND s.invoice_ts <= c.invoice_ts
                AND ABS(s.line_amount - ABS(c.line_amount)) < 0.005) AS matching_sale_lines,
             (SELECT COUNT(*) FROM (SELECT s.invoice_no, SUM(s.line_amount) AS tot FROM t s
                                    WHERE s.customer_id = c.customer_id AND s.line_type = 'sale'
                                      AND s.invoice_ts <= c.invoice_ts GROUP BY 1)
              WHERE ABS(tot - ABS(c.line_amount)) < 0.005) AS matching_sale_invoices
           FROM c)
SELECT source_row, invoice_no, stock_code, customer_id, line_amount, matching_sale_lines, matching_sale_invoices
FROM m WHERE (matching_sale_lines > 0 OR matching_sale_invoices > 0) AND source_row <> 222681
ORDER BY ABS(line_amount) DESC, source_row""")
show("G2b total of those other candidates (the X for the README)", """
WITH c AS (SELECT source_row, customer_id, invoice_ts, line_amount
           FROM t WHERE line_type = 'cancellation' AND is_non_product
                    AND ABS(line_amount) > 1000 AND customer_id IS NOT NULL AND source_row <> 222681),
     m AS (SELECT c.*,
             (SELECT COUNT(*) FROM t s WHERE s.customer_id = c.customer_id AND s.line_type = 'sale'
                AND s.invoice_ts <= c.invoice_ts
                AND ABS(s.line_amount - ABS(c.line_amount)) < 0.005) AS ml,
             (SELECT COUNT(*) FROM (SELECT s.invoice_no, SUM(s.line_amount) AS tot FROM t s
                                    WHERE s.customer_id = c.customer_id AND s.line_type = 'sale'
                                      AND s.invoice_ts <= c.invoice_ts GROUP BY 1)
              WHERE ABS(tot - ABS(c.line_amount)) < 0.005) AS mi
           FROM c)
SELECT COUNT(*) FILTER (WHERE ml > 0 OR mi > 0)                                   AS candidates,
       ROUND(SUM(ABS(line_amount)) FILTER (WHERE ml > 0 OR mi > 0), 2)            AS candidates_total_abs,
       COUNT(*) FILTER (WHERE ml > 0 AND mi > 0)                                  AS match_both,
       COUNT(*) FILTER (WHERE ml > 0 AND mi = 0)                                  AS match_line_only,
       COUNT(*) FILTER (WHERE ml = 0 AND mi > 0)                                  AS match_invoice_only,
       COUNT(*)                                                                   AS all_other_nonproduct_credits_over_1000_with_customer,
       ROUND(SUM(ABS(line_amount)), 2)                                            AS all_other_total_abs
FROM m""")
show("G2c candidate total as % of merchandise net revenue", """
SELECT ROUND(100.0 * 38970.00 / SUM(line_amount), 3) AS override_pct_of_merch_net
FROM t WHERE line_type IN ('sale', 'cancellation') AND NOT is_non_product""")

# ================================================================ Round 4: junk descriptions
# Found while making sample columns deterministic: the literal description '?' exists.
# It matters for the display rule (most frequent non-null description per StockCode).
show("H1  literal '?' descriptions", """
SELECT COUNT(*) FILTER (WHERE TRIM(Description) = '?')                                AS lines_with_question_mark,
       COUNT(DISTINCT UPPER(TRIM(StockCode))) FILTER (WHERE TRIM(Description) = '?')  AS codes_affected
FROM raw""")
show("H1b codes whose single most frequent description is '?' (ties broken alphabetically)", """
WITH c AS (SELECT UPPER(TRIM(StockCode)) AS code, TRIM(Description) AS d, COUNT(*) AS n
           FROM raw WHERE Description IS NOT NULL GROUP BY 1, 2),
     r AS (SELECT *, ROW_NUMBER() OVER (PARTITION BY code ORDER BY n DESC, d) AS rn FROM c)
SELECT COUNT(*) AS codes_where_question_mark_is_top_description FROM r WHERE rn = 1 AND d = '?'""")

OUT.write_text("\n".join(lines).lstrip() + "\n", encoding="utf-8")
print(f"\n(output also written to {OUT.name})")
