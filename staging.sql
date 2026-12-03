-- staging.sql: cleaned table, flags, and data quality checks (DuckDB dialect).
-- Executed by pipeline.py after it loads raw_retail and load_audit. Every
-- statement is CREATE OR REPLACE, so the file can be rerun safely.
--
-- Inputs created by pipeline.py before this file runs:
--   raw_retail: the source file loaded untouched, plus
--     source_row BIGINT  -- assigned ONCE at read time from file order, before any
--                        -- filtering, and persisted in the Parquet cache.
--                        -- Zero-based dataframe position, NOT the spreadsheet row:
--                        -- spreadsheet row = source_row + 2 (header row, 1-based rows)
--     InvoiceNo VARCHAR, StockCode VARCHAR, Description VARCHAR, Quantity BIGINT,
--     InvoiceDate TIMESTAMP, UnitPrice DOUBLE, CustomerID VARCHAR, Country VARCHAR
--   load_audit: exactly one row, replaced on every run:
--     source_file VARCHAR, source_rows BIGINT, source_sha256 VARCHAR, loaded_at TIMESTAMP
--     source_rows is counted from the dataframe pipeline.py read from the file, so the
--     source -> raw comparison lives in chk_results with every other check.
--     source_sha256 fingerprints the exact input file (UCI publishes no checksum).
--
-- Design (decisions D6, R7 in DECISION_LOG.md): no row is deleted. Every source row
-- lands in stg_transactions with one precedence-ordered line_type plus overlapping
-- flags; each metric view states its own filter. Raw columns stay raw: the one
-- evidence-backed correction is carried in separate columns (effective_stock_code,
-- is_override), never by editing stock_code.


-- Non-merchandise rules. judgment_call = TRUE marks rules that move a number and need
-- their reason stated in the README. Verified against the data in step 0b: every rule
-- matches at least one code. Matching is done on effective_stock_code (see below).
CREATE OR REPLACE TABLE ref_non_product_rules AS
SELECT * FROM (VALUES
    ('POST',         'exact',  'postage charge, not merchandise',            FALSE),
    ('DOT',          'exact',  'dotcom postage charge, not merchandise',     FALSE),
    ('C2',           'exact',  'carriage charge, not merchandise',           FALSE),
    ('M',            'exact',  'manual entry, contents unknown',             FALSE),
    ('D',            'exact',  'discount line',                              FALSE),
    ('S',            'exact',  'samples',                                    FALSE),
    ('B',            'exact',  'bad debt adjustment',                        FALSE),
    ('CRUK',         'exact',  'charity commission',                         FALSE),
    ('AMAZONFEE',    'exact',  'marketplace fee',                            FALSE),
    ('BANK CHARGES', 'exact',  'bank charges',                               FALSE),
    ('PADS',         'exact',  'real product sold at near-zero price (total GBP 0.00); excluded so it cannot rank or skew per-unit figures; immaterial either way', TRUE),
    ('GIFT_',        'prefix', 'gift vouchers are stored value, not merchandise (total GBP 685.81); immaterial either way', TRUE)
) AS t(pattern, match_type, reason, judgment_call);


-- Evidence-backed cross-code reversal corrections (decision R7). This is NOT inferred
-- matching: a row belongs here only with specific, recorded evidence. The composite key
-- (source_row, invoice_no, raw stock_code, line_amount) means a changed input file cannot
-- silently re-target another row; chk_results fails unless each row matches exactly one
-- staging line. Known limitation: the corrected line has quantity -1, not -60, so
-- unit-based measures for the effective code would be inconsistent (revenue only).
CREATE OR REPLACE TABLE ref_reversal_overrides AS
SELECT * FROM (VALUES
    (CAST(222681 AS BIGINT), 'C556445', 'M', CAST(-38970.00 AS DOUBLE), '22502',
     'Reverses sale 556444 (source_row 222680, 22502 PICNIC BASKET WICKER 60 PIECES, 60 x 649.50 = 38970.00): same customer 15098 and country, exact amount, 3 minutes later (2011-06-10 15:28 vs 15:31), each invoice has one line, only two lines in the data have an absolute amount of 38970.00. See DECISION_LOG.md R7.')
) AS t(source_row, invoice_no, stock_code, line_amount, effective_stock_code, evidence);


CREATE OR REPLACE TABLE stg_transactions AS
WITH typed AS (
    SELECT
        source_row,
        TRIM(InvoiceNo)                                   AS invoice_no,
        UPPER(TRIM(StockCode))                            AS stock_code,
        NULLIF(TRIM(Description), '')                     AS description,
        CAST(Quantity AS INTEGER)                         AS quantity,
        CAST(UnitPrice AS DOUBLE)                         AS unit_price,
        CAST(InvoiceDate AS TIMESTAMP)                    AS invoice_ts,
        -- Defensive: step 0b found CustomerID already clean (no '.0' suffixes), but
        -- Excel readers differ, so a float-style id is normalised rather than trusted.
        NULLIF(regexp_replace(TRIM(CustomerID), '\.0$', ''), '') AS customer_id,
        TRIM(Country)                                     AS country
    FROM raw_retail
),
eff AS (
    SELECT
        t.*,
        COALESCE(o.effective_stock_code, t.stock_code)    AS effective_stock_code,
        o.source_row IS NOT NULL                          AS is_override
    FROM typed t
    LEFT JOIN ref_reversal_overrides o
           ON  t.source_row = o.source_row
           AND t.invoice_no = o.invoice_no
           AND t.stock_code = o.stock_code
           AND ABS(t.quantity * t.unit_price - o.line_amount) < 0.005
),
flagged AS (
    SELECT
        e.*,
        CAST(date_trunc('month', e.invoice_ts) AS DATE)   AS invoice_month,
        e.quantity * e.unit_price                         AS line_amount,
        e.customer_id IS NOT NULL                         AS has_customer,
        -- EXISTS rather than a JOIN: a code matching two rules must not duplicate the row.
        -- Uses effective_stock_code, so a corrected line follows its corrected code.
        EXISTS (
            SELECT 1 FROM ref_non_product_rules r
            WHERE (r.match_type = 'exact'  AND e.effective_stock_code = r.pattern)
               OR (r.match_type = 'prefix' AND starts_with(e.effective_stock_code, r.pattern))
        )                                                 AS is_non_product,

        -- Exact duplicates across all 8 source columns (RAW stock code, never the
        -- effective one); first occurrence is not flagged. Window PARTITION BY groups
        -- NULLs together, so null descriptions/customers match.
        ROW_NUMBER() OVER (
            PARTITION BY e.invoice_no, e.stock_code, e.description, e.quantity,
                         e.invoice_ts, e.unit_price, e.customer_id, e.country
            ORDER BY e.source_row
        ) > 1                                             AS is_duplicate,

        -- Mutually exclusive buckets; order of WHENs is the precedence rule. Uses the
        -- RAW stock code, so the override cannot change a line's class.
        CASE
            WHEN starts_with(e.invoice_no, 'A') OR e.stock_code = 'B'
                                                     THEN 'bad_debt_adjustment'
            WHEN starts_with(e.invoice_no, 'C')      THEN 'cancellation'
            -- Negative quantity with a positive price but no C invoice. Empty in this
            -- dataset (step 0b: 0 lines); kept as a guard so a change in the data is
            -- visible instead of silently dropping returns from revenue.
            WHEN e.quantity < 0 AND e.unit_price > 0 THEN 'unmarked_return'
            WHEN e.quantity < 0                      THEN 'stock_adjustment'
            WHEN e.unit_price = 0                    THEN 'zero_price'
            WHEN e.quantity > 0 AND e.unit_price > 0 THEN 'sale'
            ELSE 'unclassified'   -- e.g. negative price outside an A invoice; chk_results fails
        END                                               AS line_type
    FROM eff e
)
SELECT
    *,
    -- Rows that can contribute to revenue at all. Metric views add their own
    -- filters on top (e.g. NOT is_non_product for merchandise revenue).
    -- Duplicates are flag-only (decision R1): an identical line can be a real repeated
    -- scan, so they stay in scope and summary_duplicate_sensitivity reports their impact.
    -- 'unmarked_return' is outside this list; it is empty today and chk_results warns
    -- (unmarked_return_lines) if that ever changes.
    (line_type IN ('sale', 'cancellation')) AS in_revenue_scope
FROM flagged;


-- Data quality checks. pipeline.py exits non-zero if any 'fail' row has a violation
-- count that is > 0 or NULL, and prints every row (warn rows are quoted in the README).
CREATE OR REPLACE VIEW chk_results AS
-- A NULL violation count must never read as a pass. load_audit must hold exactly
-- one row (pipeline.py replaces it each run); anything else counts as a violation.
SELECT 'load_audit_has_one_row' AS check_name, 'fail' AS severity,
       CASE WHEN (SELECT COUNT(*) FROM load_audit) = 1 THEN 0 ELSE 1 END AS violations
UNION ALL
-- Every count below would be 0 on an empty table, so emptiness is its own failure.
SELECT 'raw_retail_nonempty', 'fail',
       CASE WHEN (SELECT COUNT(*) FROM raw_retail) > 0 THEN 0 ELSE 1 END
UNION ALL
SELECT 'source_to_raw_row_count', 'fail',
       COALESCE(ABS((SELECT MAX(source_rows) FROM load_audit)
                  - (SELECT COUNT(*) FROM raw_retail)), 1)
UNION ALL
-- source_to_raw catches load bugs but NOT a truncated or cut-off file (the file and the
-- table would both be short and still agree). This is the guard for that: 541,909 is the
-- row count UCI documents for this fixed dataset (num_instances in its dataset metadata,
-- verified), so any other count means a different or damaged file and must stop the run.
-- Trade-off: --source can only load a file with exactly this many rows.
SELECT 'source_vs_documented_row_count', 'fail',
       COALESCE(ABS((SELECT MAX(source_rows) FROM load_audit) - 541909), 1)
UNION ALL
SELECT 'raw_to_staging_row_count', 'fail',
       ABS((SELECT COUNT(*) FROM raw_retail)
         - (SELECT COUNT(*) FROM stg_transactions))
UNION ALL
SELECT 'unclassified_lines', 'fail', COUNT(*)
FROM stg_transactions WHERE line_type = 'unclassified'
UNION ALL
SELECT 'duplicate_source_row', 'fail', COUNT(*) - COUNT(DISTINCT source_row)
FROM stg_transactions
UNION ALL
SELECT 'null_invoice_ts', 'fail', COUNT(*)
FROM stg_transactions WHERE invoice_ts IS NULL
UNION ALL
-- A NULL amount silently drops out of every SUM, which would break the
-- "classes sum to total" reconciliation without any check noticing.
SELECT 'null_quantity_or_price', 'fail', COUNT(*)
FROM stg_transactions WHERE quantity IS NULL OR unit_price IS NULL
UNION ALL
-- R7: every override row must match exactly one staging line on the full composite
-- key. Without this, a changed input file would turn the correction into a silent no-op.
SELECT 'reversal_override_matches_exactly_one_line', 'fail', COUNT(*)
FROM ref_reversal_overrides o
WHERE (SELECT COUNT(*) FROM stg_transactions s
       WHERE s.source_row = o.source_row AND s.invoice_no = o.invoice_no
         AND s.stock_code = o.stock_code
         AND ABS(s.line_amount - o.line_amount) < 0.005) <> 1
UNION ALL
-- The flag and the table must agree in both directions.
SELECT 'override_flag_count_matches_table', 'fail',
       ABS((SELECT COUNT(*) FROM stg_transactions WHERE is_override)
         - (SELECT COUNT(*) FROM ref_reversal_overrides))
UNION ALL
SELECT 'invoice_ts_outside_expected_range', 'warn', COUNT(*)
FROM stg_transactions
WHERE invoice_ts < TIMESTAMP '2010-12-01' OR invoice_ts >= TIMESTAMP '2011-12-10'
UNION ALL
-- Empty today (step 0b); excluded from revenue if it ever appears.
SELECT 'unmarked_return_lines', 'warn', COUNT(*)
FROM stg_transactions WHERE line_type = 'unmarked_return'
UNION ALL
SELECT 'cancellation_with_nonnegative_qty', 'warn', COUNT(*)
FROM stg_transactions WHERE line_type = 'cancellation' AND quantity >= 0
UNION ALL
-- Order-grain risks: AOV and retention assume one customer and one month per invoice.
SELECT 'invoice_spans_multiple_customers', 'warn', COUNT(*) FROM (
    SELECT invoice_no FROM stg_transactions WHERE has_customer
    GROUP BY invoice_no HAVING COUNT(DISTINCT customer_id) > 1)
UNION ALL
SELECT 'invoice_spans_multiple_months', 'warn', COUNT(*) FROM (
    SELECT invoice_no FROM stg_transactions
    GROUP BY invoice_no HAVING COUNT(DISTINCT invoice_month) > 1)
UNION ALL
-- Step 0b: 43 invoices differ by up to 1 minute. Order-level views must take one
-- timestamp per invoice (MIN) instead of grouping on invoice_ts.
SELECT 'invoice_spans_multiple_timestamps', 'warn', COUNT(*) FROM (
    SELECT invoice_no FROM stg_transactions
    GROUP BY invoice_no HAVING COUNT(DISTINCT invoice_ts) > 1)
UNION ALL
-- Revenue, AOV and products use the invoice's country, so that must be single-valued.
SELECT 'invoice_spans_multiple_countries', 'warn', COUNT(*) FROM (
    SELECT invoice_no FROM stg_transactions
    GROUP BY invoice_no HAVING COUNT(DISTINCT country) > 1)
UNION ALL
-- Customer-level metrics use first-invoice country; this counts who that affects.
SELECT 'customer_in_multiple_countries', 'warn', COUNT(*) FROM (
    SELECT customer_id FROM stg_transactions WHERE has_customer
    GROUP BY customer_id HAVING COUNT(DISTINCT country) > 1);


-- Reconciliation summary for the README: every source row and pound accounted for.
CREATE OR REPLACE VIEW summary_line_types AS
SELECT
    line_type,
    is_non_product,
    is_duplicate,
    COUNT(*)                       AS line_count,
    ROUND(SUM(line_amount), 2)     AS total_amount,
    COUNT(*) FILTER (WHERE NOT has_customer) AS lines_without_customer
FROM stg_transactions
GROUP BY ALL
ORDER BY line_type, is_non_product, is_duplicate;


-- How much the duplicate decision moves the numbers. Quote this in the README.
CREATE OR REPLACE VIEW summary_duplicate_sensitivity AS
SELECT
    ROUND(SUM(line_amount), 2)                                  AS net_revenue_with_duplicates,
    ROUND(SUM(line_amount) FILTER (WHERE NOT is_duplicate), 2)  AS net_revenue_without_duplicates,
    ROUND(100.0 * SUM(line_amount) FILTER (WHERE is_duplicate)
          / NULLIF(SUM(line_amount), 0), 3)                     AS duplicate_share_pct,
    COUNT(*) FILTER (WHERE is_duplicate)                        AS duplicate_lines
FROM stg_transactions
WHERE in_revenue_scope AND NOT is_non_product;


-- Review aid: every stock code that doesn't look like a standard product code
-- (five digits plus an optional one- or two-letter suffix, e.g. 85123A). Grouped on the
-- RAW code; overridden_lines shows how many of a code's lines were corrected away.
-- Anything here with already_excluded = FALSE needs an explicit include/exclude decision.
CREATE OR REPLACE VIEW review_nonstandard_codes AS
SELECT
    stock_code,
    ANY_VALUE(description)         AS sample_description,
    COUNT(*)                       AS line_count,
    ROUND(SUM(line_amount), 2)     AS total_amount,
    BOOL_OR(is_non_product)        AS already_excluded,
    COUNT(*) FILTER (WHERE is_override) AS overridden_lines
FROM stg_transactions
WHERE NOT regexp_full_match(stock_code, '[0-9]{5}[A-Z]{0,2}')
GROUP BY stock_code
ORDER BY already_excluded, line_count DESC, stock_code;
