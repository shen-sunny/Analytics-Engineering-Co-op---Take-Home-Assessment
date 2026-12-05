# Decision log

Source for the README's trade-offs section and for the technical walkthrough.
Status: **decided** = locked; **revisit** = deliberately provisional, to be settled with data.

## Scope and architecture

| # | Decision | Why | Status |
|---|---|---|---|
| D1 | Go deep on pipeline + metrics layer; minimal dashboard | Cleaning decisions drive every KPI's correctness; evaluators weight decisions over polish | decided |
| D2 | Build all 5 KPIs, vary depth | Once the fact table exists each KPI is a short GROUP BY; cutting one saves little | decided |
| D3 | DuckDB file + Streamlit, live queries | Few hundred thousand rows; filters answered in milliseconds; no pre-aggregation needed | decided |
| D4 | Skip dbt | Setup/explanation overhead outweighs benefit at this size | decided |
| D5 | Each KPI defined once as a DuckDB table macro (optional date + country params); the 5 KPI views call it unfiltered, the dashboard calls it filtered | One code path, so views and dashboard cannot drift | decided |
| D6 | Never delete rows: one precedence-ordered `line_type` plus overlapping flags (`is_non_product`, `is_duplicate`, `has_customer`); each metric states its own filter | Assumptions stay inspectable; enables row-count reconciliation | decided |
| D7 | Dashboard capped at 35 min; hard checkpoint at 2.5 h | Protects the pipeline/metrics work | decided |

## Metric definitions

| # | Decision | Why | Status |
|---|---|---|---|
| M1 | Cancellation = invoice starting with `C`. Non-C negative quantity at positive price = `unmarked_return`; at zero price = `stock_adjustment` | C-prefix and negative quantity are different sets | decided |
| M2 | Monthly revenue shows gross sales, cancellations, net; net is the headline. Headline excludes non-product codes, reported as a separate "other charges" line | Netting stays inspectable; nothing silently disappears | decided |
| M3 | Cancellations are booked in the cancellation month (no link back to the original sale) | Data has no reference field; document the caveat | decided |
| M4 | AOV = gross order value per non-cancelled invoice | Counting cancellation invoices in the denominator makes AOV meaningless | decided |
| M5 | Retention = of customers with a non-cancelled purchase in month M, share also purchasing in M+1; null CustomerID excluded; cohort definition rejected (data starts Dec 2010, so early cohorts are left-censored) | Matches the spec literally; one number per month | decided |
| M6 | Retention and the date filter: show month M only if M+1 is inside the selected range; mark Nov->Dec 2011 as partial (data ends 9 Dec 2011) | Avoids understated edge points | decided |
| M7 | Retention tile value: **pooled ratio** (customers retained / customers at risk, summed over the months shown), excluding the partial Nov -> Dec 2011 point | A pooled ratio weights each month by its customers; an average of monthly rates would not, and a "latest month" would be the partial one | decided in Step 3-4 |
| M8 | Country: revenue, AOV, products use the invoice's country; retention and CLV use the customer's first-invoice country (first sale invoice, else first in-scope line; tie-break by `invoice_ts, invoice_no, source_row`) | First-invoice needs no tie-breaker beyond the sort | decided |
| M9 | CLV proxy includes cancellation-only customers with negative revenue; add `has_sale_in_window` flag and report the count. Build from the revenue aggregate, then left join country | Makes the reconciliation testable: sum of CLV = net in-scope merchandise revenue for lines with a customer | decided |
| M10 | Products ranked by StockCode; display the most frequent non-null description, ties broken by most recent invoice; if a code has only null descriptions, display the StockCode itself | Descriptions are not unique per code (642 codes have several); 1,454 lines have null descriptions | decided |

## Revisit after profiling (step 0b)

1. **Duplicate default.** Currently flag-only, kept in revenue, with a sensitivity number. Removing them is the stronger claim and needs evidence.
2. **Outlier handling.** E.g. the large +/- 80,995-unit order/cancellation pair: net-neutral, but it distorts gross sales and AOV.
3. **`unmarked_return` scope.** Currently outside `in_revenue_scope`, which overstates net revenue by its total.

Also confirm: `PADS` and `GIFT_` exclusions (judgment calls), `review_nonstandard_codes` output, multi-country and multi-customer invoice counts.

## Step 0 findings

- `urllib` failed with `CERTIFICATE_VERIFY_FAILED`: python.org builds on macOS ship without root certs. Fixed with `certifi`'s CA bundle rather than disabling verification.
- Download goes to a `.part` file and is renamed on success, so a failed download cannot leave a corrupt zip that later runs mistake for complete. Tested: a junk leftover `.part` was overwritten and no `.part` remained afterwards.
- Amendment (after review): extraction is now also atomic (`.part` then replace) and **always runs**, so the xlsx can never disagree with the zip (removes the stale-file risk without needing an audit). Download remains skip-if-present. `urlopen` has a 120 s timeout, which applies per socket operation, not to the whole download.
- Parquet is **rebuilt on every run** (it re-reads the whole xlsx, ~10 s). It is a typed, fast-to-read copy for later steps, not a skip-if-present cache; the earlier wording ("read once") was wrong.
- `--source FILE.xlsx` uses a local file and skips download and extraction; rejects a missing or non-xlsx path with exit code 1.
- The script prints the SHA-256 of the xlsx it actually read. UCI publishes no checksum, so this does not verify against a known value; it proves that runs used identical input. Tested: plain run, `--source`, and a fresh re-download all gave `43465a06...6424676d`. **Carry into steps 1-2:** add `source_sha256` to `load_audit` (and update the `staging.sql` header).
- `python -I` is not a sandbox. It only blocks import hijacking from the script directory and `PYTHON*` env vars. The protections that matter are the fixed output path and the single-member check. The README run command must be plain `python pipeline.py`; plain `python pipeline.py` was tested and works.
- The xlsx `Description` column contains stray numeric values; Parquet rejected the mixed column. All text columns are now read as strings. **Follow up in 0b:** how many such rows, and what they are.
- Row count after the read: **541,909**, matching the documented UCI size (still to be encoded as a warn-level check in step 1-2).
- Verify in 0b: no literal `"nan"` strings in `CustomerID` (expected count: 0).

## Step 0b profiling findings (source: profiling_output.txt, produced by profile_data.py)

Facts (all from the run; `sale` below = lines classed `sale` by the plan's precedence order, non-product codes included unless stated):

- 541,909 rows; 2010-12-01 08:26 to 2011-12-09 12:50; 25,900 invoices; 4,372 customers; 3,958 StockCodes (after UPPER+TRIM).
- Null CustomerID: 135,080 rows = **24.93% of rows**, but **16.37% of gross sales** (14.70% for merchandise only). The earlier "about 25% of revenue" claim was wrong: 25% is the row share.
- CustomerID loaded cleanly (5-digit strings, 12346-18287): 0 values ending `.0`, 0 literal `nan`. The `\.0$` regex in the draft staging.sql is dead code (harmless).
- Invoices: 22,061 start with a digit, 3,836 with `C` (9,288 lines), 3 with `A`; no other letters; 0 off-pattern.
- Line counts: C-invoice lines 9,288 (none with qty >= 0); non-C negative qty with positive price **0**; non-C negative qty at price 0: 1,336 (all without customer); zero-price lines 2,515; negative-price lines 2 (both `A` bad-debt invoices); zero-qty lines 0; `unclassified` 0.
- line_type totals: sale 530,103 lines / 10,655,622.48; cancellation 9,288 / -896,812.49; stock_adjustment 1,336 / 0; zero_price 1,179 / 0; bad_debt_adjustment 3 / -11,062.06.
- Exact duplicates: 5,268 lines, 21,740.98 across all lines (only 43 without a customer). On merchandise in-scope net revenue: 9,792,708.88 with vs 9,771,318.16 without = 21,390.72, **0.218%**.
- Largest lines: 80,995-unit pair (customer 16446, code 23843, +/-168,469.60) fully reversed, net qty 0. A second pair: 74,215 units (customer 12346, code 23166, +/-77,183.60) fully reversed. Third: sale of 22502 for 38,970.00 reversed by C556445 booked under StockCode **M (Manual)**, so by StockCode 22502 nets +39,619.50. Other big lines are AMAZONFEE credit notes (no customer). 17 lines with |amount| >= 10,000 (11 without customer).
- The two giant reversed invoices (581483, 541431) are 2.39% of gross merchandise sales; merchandise AOV mean 519.47 (507.10 without them), median 302.59, over 19,773 invoices.
- Non-standard stock codes: 32; 16 already excluded (all 12 rules match data), 16 not excluded, all `DCGS*` (party bags, dog collars, ashtray; sum 398.45). Judgment calls are immaterial: GIFT_ vouchers sum 685.81, PADS sums 0.00.
- Description quirk from step 0: 1 numeric description (source_row 420391, StockCode 23343, Description "20713", qty -400, price 0); 1,454 null descriptions.
- 642 StockCodes have more than one description (case differences do not explain it: still 642 ignoring case).
- UPPER(TRIM) is not a no-op: distinct codes 4,070 -> 3,958 (112 merged); 117 lowercase variants on 1,977 lines. **Withdrawn:** an earlier note here said the 8 largest samples showed identical descriptions for the lowercase and uppercase variants. That rested on arbitrary `ANY_VALUE` picks (found nondeterministic in Step 1-2); under a deterministic pick the pairs are not always identical. The evidence for R6 is the F4 test below (variants share at least one description), not the samples.
- Invoice grain: 0 invoices span multiple customers, countries, or months; 0 mix null and known customers; 43 span more than one timestamp (max spread 1 minute). 8 of 4,372 customers appear in multiple countries.

Contradictions with plan assumptions: (1) "25% of revenue has no customer" (see above); (2) `unmarked_return` is empty, so revisit item 3 is moot; (3) cancellations do not always reverse within the same StockCode (22502 / M example); (4) "non-cancelled invoice" does not mean "not reversed": the two giant invoices still count as orders in AOV.

Revisit-item status at the time of profiling (superseded by "Decisions after step 0b" below):
1. Duplicates: evidence does not support removal (0.218%); proposed: keep flag-only default.
2. Outliers: net-neutral for net revenue, but they move gross sales (2.39%) and AOV (-2.4% if removed); proposed options: leave in and caveat, or add a documented "fully reversed order" exclusion for AOV.
3. `unmarked_return`: 0 lines; proposed: keep the class and its warn check as a guard, treat the revisit as resolved.

New decisions to make: Top Products netting rule when the cancellation is booked under a different StockCode; keep `DCGS*` as merchandise; document UPPER(TRIM) code normalization.

## Round 2 profiling findings (F1-F4, same script and output file)

- **22502 is in the top 10.** Under the current logic (net merchandise revenue by StockCode) it ranks **9th** at 51,041.37. Without the 38,970.00 reversal booked under StockCode `M` it would be 12,071.37, rank **169**. The reversal is 0.398% of merchandise net revenue (larger than the 0.218% duplicate effect). The 38,970 line is described "PICNIC BASKET WICKER 60 PIECES" while the code's most common description is "PICNIC BASKET WICKER SMALL".
- **Cross-code credit lines are more than a one-off, but only 22502 is proven.** 66 cancellation lines sit under non-product codes with |amount| > 1,000 (total -355,021.19): `AMAZONFEE` 30 (all without customer), `M` 31 (10 without customer), `CRUK` 2, `BANK CHARGES` 1, `D` 1, `POST` 1. Of the 25 with a customer, 6 have a same-customer earlier sale *line* of matching amount and 8 have a matching sale *invoice* total (10 with either). Amount matches are circumstantial (a round or repeated amount can coincide); the 38,970 case is the only large, specific one.
- **zero_price reconciles.** All price-0 lines = 2,515 = stock_adjustment 1,336 + zero_price 1,179; 0 price-0 lines in any other class.
- **Code normalization verified.** TRIM alone merges nothing (0 padded codes; 4,070 distinct before and after TRIM). UPPER merges 4,070 -> 3,958 = **112 groups, each with exactly 2 variants**. 110 groups: all variants share a description. 2 groups (`72803B`, `84971L`, 1 line each): one variant has no description, so sharing cannot be checked. **0 groups** whose variants have no description in common. (117 lowercase variants exist; 5 have no uppercase twin, so UPPER only renames them.)

## Decisions after step 0b

| # | Decision | Why | Status |
|---|---|---|---|
| R1 | Duplicates: keep flag-only default; report the sensitivity in the README (profiled: 0.218% of merchandise net revenue, £21,390.72; **to be recomputed from the final views**, since the R7 override lowers merchandise net revenue by £38,970.00, see P2) | Nothing in the data justifies removal | decided |
| R2 | `unmarked_return`: resolved/moot. The class has 0 lines because all 1,336 non-C negative-quantity lines are priced 0 (they are `stock_adjustment`). Keep the class and its warn check as a guard | Costs nothing; would catch a future change in the data | decided |
| R3 | Outliers: leave in and caveat. AOV tile shows the mean with the median as the robust companion: overall mean £519.47 (£507.10 without the two giant reversed invoices, -2.4%), median £302.59; the per-month effect is measured in Step 3-4 once the AOV view exists (see P1) | Effect is small and known; a reversal-matching rule is real logic with edge cases the timebox cannot absorb | decided |
| R4 | **No inferred cancellation matching** (no heuristics guessing which cancellation reverses which sale); only evidence-specific corrections, recorded in a reference table (see R7). README lists the known cases where it matters, each with its measured effect: the 22502/`M` cross-code reversal (£38,970.00, corrected by R7); the two same-code giant pairs (net-neutral, but inflating gross sales and AOV); and the other non-product credits over £1,000 with a customer: **9 amount-matched candidates totaling £22,781.13 in absolute value, left as booked and unverified, out of £64,043.06 of such credits in total (24 lines excluding the corrected one)**. `AMAZONFEE` credit lines are excluded as marketplace fees (description "AMAZON FEE", no customer), not treated as reversals of sales; that is a classification from the description and cannot be verified against a sale because they carry no CustomerID. Generalized reversal matching goes in next steps | Heuristic matching is unreliable: amount matches are circumstantial (5 of the 9 candidates belong to repeat buyer 12744, where coincidental amounts are likely). A correction backed by same-customer, exact-amount, timing evidence is a documented data fix, not a guess; all other candidates stay as booked and are listed as unverified | decided |
| R5 | `DCGS*` codes (16 codes, £398.45) stay as merchandise; record that the review view surfaced them and the choice was deliberate. `PADS` (£0.00) and `GIFT_` (£685.81) exclusions are immaterial either way | Look like real products; immaterial | decided |
| R6 | Keep `UPPER(TRIM())` on StockCode. README wording: "112 case variants merged (TRIM alone merges nothing); 110 verified to share a description, 2 not verifiable (one variant has no description), 0 contradicted" | Verified in F4 | decided |
| R7 | **Override, not footnote.** One evidence-backed correction: the C556445 line (source_row 222681, booked under `M`, -£38,970.00) is treated as StockCode 22502. Implemented as a one-row reference table `ref_reversal_overrides` holding the composite key (`source_row`, `invoice_no`, raw `stock_code`, `line_amount`), the effective code (22502) and the evidence text. Staging keeps the raw `stock_code` and adds `effective_stock_code` plus `is_override`. `effective_stock_code` drives `is_non_product` and **every product-level view**; the duplicate window keeps using the raw code. A fail-level check requires every override row to match exactly one staging line on the full composite key, so a changed input file cannot silently turn it into a no-op or re-target another row. **Known limitation:** the override line has quantity -1, not -60, so unit-based measures for 22502 would be inconsistent; only revenue measures are in scope | A footnote leaves a known-wrong bar (rank 9 vs evidence-based rank 169) in a required chart and leaves the £38,970.00 (0.398%) overstatement in merchandise net revenue; a single evidence-specific correction is the same kind of thing as `ref_non_product_rules`, not inferred matching | decided (evidence verified, see round 3) |
| R8 | CLV proxy caveat uses the measured shares of customer-less revenue: **16.37% of gross sales (14.70% for merchandise only)**, not "about 25%" (24.93% is the share of *rows*). Cancellation-only customers stay in with negative revenue (M9) | Profiling corrected the earlier claim | decided |
| R9 | The documented row count is a **fail-level** check (`source_vs_documented_row_count`, 541,909). The figure was verified against UCI's own dataset metadata (`num_instances: 541909`), not just recalled. Rejected alternative: failing on a SHA-256 mismatch against `43465a06...6424676d`, which would also reject a legitimate re-export through `--source`. Trade-off: `--source` only accepts a file with exactly this many rows. Known remaining gap: a file with the right row count but altered content passes this check; the printed SHA-256 and the regression diff are the defenses there | `source_to_raw_row_count` compares the file's row count with the table's, so a cut-off file (short in both) passes it. Only a check against a fixed expected count catches truncation, and the dataset is fixed | decided |

## Round 3: evidence for the R7 override (G1-G2, same script and output file)

Condition set in advance: same CustomerID, exact amount, and sensible timing; otherwise fall back to the footnote. All hold:
- Sale: source_row 222680, invoice 556444, StockCode 22502 "PICNIC BASKET WICKER 60 PIECES", 60 x £649.50 = £38,970.00, customer 15098, United Kingdom, 2011-06-10 15:28.
- Cancellation: source_row 222681, invoice C556445, StockCode `M` "Manual", qty -1 x £38,970.00 = -£38,970.00, customer 15098, United Kingdom, 2011-06-10 15:31.
- Same customer: yes. Same country: yes. Exact amount: yes. Sale to cancellation: **3 minutes**. Each invoice has exactly one line. Descriptions differ (that is the cross-code part).
- Uniqueness: only 2 lines in the whole data have |amount| = £38,970.00 (this pair, one positive). Customer 15098 has 5 lines in total, 4 of them on 22502.
- Cost of the override: it moves £38,970.00 (0.398% of merchandise net revenue, before the override) out of the non-product `M` bucket and into 22502's net.
- **Other candidates (the X for the README):** 9 other amount-matched credit lines, all under `M`, total **£22,781.13** in absolute value (3 match both a sale line and a sale invoice total, 2 line only, 4 invoice only). They are left as booked. 5 of the 9 belong to customer 12744, which weakens the evidence (a repeat buyer makes coincidental amounts more likely). The other 24 non-product credits over 1,000 with a customer total £64,043.06 in absolute value, and 9 of them are those candidates.
- Known limitation: the override line has qty -1, not -60, so unit-based measures for 22502 would be inconsistent. Only revenue measures are in scope.
- Design notes for step 1-2: key the override on more than `source_row` (also `invoice_no`, raw `stock_code` and `line_amount`) so a changed input file cannot silently re-target another row; `is_non_product` and all product-level views must use `effective_stock_code`; the duplicate window keeps using the raw code.

## Pending (carried forward, must not drop)

| # | Item | Where it is resolved |
|---|---|---|
| P1 | R3: per-month effect of the two giant reversed invoices on AOV (only the overall effect is known: mean £519.47 vs £507.10) | **Done in Step 3-4** (`verification/readme_figures_output.txt`, P1): excluding the two giant invoices lowers the mean by 11.40% in Jan 2011 (£621.58 to £550.69) and 27.28% in Dec 2011 (£754.28 to £548.50), and by 0.00% in every other month; overall -2.38%; the median moves from £302.59 to £302.58. R3 stands, but any monthly AOV chart must show the median beside the mean |
| P2 | **Every percentage in the README must come from a query.** Recompute from the final views: R1's duplicate sensitivity (shifts slightly because the R7 override lowers merchandise net revenue by £38,970.00); the share that the £22,781.13 of unverified candidates represents (a hand-computed ~0.23% was mentioned in discussion and is **not** to be used); the override's own share of merchandise net revenue (0.398% was measured before the override) | **Partly done in Step 1-2.** From `summary_duplicate_sensitivity` (query-derived): merchandise net revenue with duplicates £9,753,738.88, without £9,732,348.16, difference £21,390.72, duplicate share **0.219%** (was 0.218% before the override). The override's share of merchandise net revenue: 0.398% against the pre-override denominator (£9,792,708.88), 0.400% against the post-override one (G2c); quote one and say which. **Done in Step 3-4** (`verification/readme_figures.py` writes `verification/readme_figures_output.txt`): the unverified candidates' £22,781.13 is **0.234%** of final merchandise net revenue (£9,753,738.88); the override's 0.398% / 0.400% and the duplicate 0.219% are re-confirmed by the same script. Rule going forward: a number is quoted in the README only if it appears in that output file |
| P3 | `summary_line_types` must reconcile to the line counts in the profiling output (e.g. zero_price 1,179 + stock_adjustment 1,336 = 2,515 price-0 lines) | **Done in Step 1-2.** `summary_line_types` ties to the profiling: sale 530,103 lines / £10,655,622.48, cancellation 9,288 / -£896,812.49, zero_price 1,179 / £0, and the regression diff (P5) confirms the line-type and price-0 sections match exactly |
| P4 | Source SHA-256 into `load_audit` (`source_sha256`) and into the `staging.sql` header | **Done in Step 1-2.** `load_audit` holds `source_file`, `source_rows`, `source_sha256`, `loaded_at`; the SHA-256 matches the Step 0 value (`43465a06...6424676d`) |

| P5 | **Profiling regression diff.** `profile_data.py` restates the classification inline (`line_type` precedence, non-product list, duplicate window), so it can silently drift from `staging.sql`. Re-derive the key profiling numbers through the staging views and diff them against `profiling_output.txt`: row count and date range; line_type counts and amounts; null-CustomerID shares; duplicate counts and sensitivity; non-product code totals; the C-line, price-0 and negative-price counts; the invoice-grain and multi-country counts. Expected differences, listed explicitly in advance: the R7 override changes merchandise-net figures (F1/F1b, Q6c, G2c) by £38,970.00 and moves 22502 in the product ranking; everything else must match exactly. Optional follow-up once it passes: point `profile_data.py` at the staging tables so the inline copy disappears | **Done in Step 1-2** (`python regression_check.py`): 47 sections, 34 match exactly, 13 expected differences (all appeared as predicted before the run), 0 unexpected. Proven able to fail: a staging bug and a removed override both turn it red. Rerun after any later change to staging |

Other items confirmed as logged: the display-description rule is M10; the CLV caveat figures are R8.

## Step 1-2 results (pipeline, staging, checks)

Built: `pipeline.py` (download, Parquet, DuckDB load, `staging.sql`, check report, exit code), `staging.sql`, `tests/test_checks.py`, `regression_check.py`; `profile_data.py` gained `--from-staging`.

Acceptance criteria, each demonstrated by a test that breaks something on purpose (13 tests, all pass; run `python tests/test_checks.py`):
- Exits non-zero on any fail check, including a NULL violation count: tested at the Python layer (`evaluate_checks`), at the SQL layer (COALESCE turns a NULL `source_rows` into 1), and end to end (a 2,000-row slice of the file exits non-zero). **Correction (found in review):** the first version of that end-to-end test passed for the wrong reason. The slice failed only because it did not contain source row 222681, so the override check fired; the row-count guard that is meant to catch truncation was a warning and did not stop the run. Fixed by R9; the tests now prove the guard on its own (see "Step 1-2 follow-up" below).
- Empty or truncated `raw_retail` fails the run (`raw_retail_nonempty`, `source_to_raw_row_count`).
- `load_audit` is replaced, not appended: two builds into one file leave exactly 1 row; a duplicated or empty `load_audit` fails.
- Every warn count is printed. Real run: `invoice_spans_multiple_timestamps` 43, `customer_in_multiple_countries` 8, all other warns 0; all fail checks 0.
- Beyond the criteria: shifted row positions (a changed input file) make the R7 override fail loudly, an unclassifiable line fails, and the override changes only `effective_stock_code`, never the raw code.

Test quality: the tests were mutation-checked (weakening a check on purpose in a scratch copy). That found one gap: dropping the SQL `COALESCE` did not turn the NULL test red, because the Python NULL guard covers for it. The test now also asserts the SQL layer separately; all four mutations (SQL COALESCE, Python NULL guard, override check, non-empty check) are caught.

Real-run reconciliation (from `summary_line_types`, ties to profiling): sale 530,103 / £10,655,622.48; cancellation 9,288 / -£896,812.49; stock_adjustment 1,336; zero_price 1,179; bad_debt_adjustment 3 / -£11,062.06. Merchandise net revenue after the R7 override: £9,753,738.88 (profiled £9,792,708.88 minus exactly £38,970.00).

Problems found and fixed on the way:
- Profiling sample columns used `ANY_VALUE`, and several `ORDER BY ... LIMIT` clauses had ties, so two runs of the same script could differ. Replaced with `MIN` and added tie-breakers; inline output is now identical across 3 runs and staging output across 2. The baseline `profiling_output.txt` was regenerated; only sample-label text and tied-row order changed.
- That fix withdrew one claim (see the correction under Step 0b findings).
- The literal description `?` exists: 47 lines on 47 codes, and it is the most frequent description for **0** codes, so the M10 display rule is unaffected.

## Step 1-2 follow-up: the truncation guard

- Finding: `source_to_raw_row_count` cannot see a cut-off file (file and table are both short and agree), and the documented-count check was only a warn. A truncated file would therefore have passed with a warning if the override row survived the cut or the override table were empty.
- Fix: R9 (fail-level, verified figure).
- New tests (14 in total, all pass): `test_truncated_file_is_caught_by_the_row_count_guard_alone` builds databases from a file cut at 300,000 rows (override row still present, so the override check passes) and from a 2,000-row file with the override table emptied (nothing for the override check to check); in both, the **only** failing check must be `source_vs_documented_row_count`. The end-to-end test now asserts that this guard appears on a FAILED line.
- Mutation checking is now in the repo: `python tests/mutation_check.py` weakens 4 checks in a temporary copy of `staging.sql` plus the Python NULL guard, and all 5 mutations turn the matching test red. It also exposed a limit of the harness: the end-to-end test runs `pipeline.py` as a subprocess that reads the real `staging.sql`, so an in-process patch cannot reach it. That test was verified separately by downgrading the guard in the real file (the test went red) and restoring the file byte for byte.
- The regression diff is unchanged (47 sections, 34 match, 13 expected differences, 0 unexpected).

## Step 1-2 verification pass (evidence for the README)

Run against the real database and the real spreadsheet, with one-off scripts that are not in the repo (the repo's `tests/` cover the same failure cases):

- **Money reconciles.** `SUM(Quantity * UnitPrice)` over `raw_retail` = **£9,747,747.934** (exact, as a decimal); over `stg_transactions.line_amount` the same to floating-point noise (1.8e-7); the sum of the 13 `summary_line_types` rows is £9,747,747.93. The £0.004 gap is only because each summary row is rounded to 2 dp (13 rows could drift by up to £0.065). Row counts raw / staging / summary: 541,909 each. This total is all lines, including non-product codes.
- **Classification.** First, middle and last row of each `line_type` checked against the raw row (15 rows): all correct. Independently, every one of the 541,909 rows was re-classified in pandas with the same rules: 0 mismatches.
- **`source_row` + 2 = spreadsheet row**, checked by reading cells straight from the xlsx at source rows 0, 222680, 222681 and 541908 (spreadsheet rows 2, 222682, 222683, 541910): all 8 cells equal in each case.
- **Two consecutive runs**: database content identical (md5 of raw, staging, `chk_results`, `summary_line_types`, and `load_audit` without `loaded_at`); `load_audit` has exactly 1 row; the only stdout difference is the `loaded_at` timestamp.
- **Negative tests, all exit code 1, for the intended reason:** empty `load_audit` (`load_audit_has_one_row`, plus the two NULL-sensitive checks via COALESCE); empty `raw_retail` (`raw_retail_nonempty`, `source_to_raw_row_count`, `raw_to_staging_row_count`); first 1,000 rows of the file (`source_vs_documented_row_count`, violations 540,909, plus the override checks); one UnitPrice on a non-A invoice replaced by -5 with the row count unchanged (**only** `unclassified_lines` fails, so the row-count guard is not the reason). Control: the untouched file via the same CLI exits 0. For the two tamper-the-database cases the real `main()` was run with only a post-build tamper, because a normal run always rebuilds `load_audit` and `raw_retail`.
- **SQL dialect.** The script ran on the first execution with no syntax or function-name fixes (`regexp_full_match`, `starts_with`, `FILTER`, `GROUP BY ALL`, `BOOL_OR` all worked), and all views execute (`review_nonstandard_codes` returns 32 rows, as profiled). Changes relative to the last draft were design changes, not dialect fixes: the R7 override (table, `effective_stock_code`, `is_override`, `is_non_product` on the effective code), two override checks, `source_sha256` in the `load_audit` header, an `invoice_spans_multiple_timestamps` warn, the row-count guard promoted to fail (R9), an `overridden_lines` column and tie-break order in the review view, and a correction of the `raw_retail` header comment (Quantity arrives as BIGINT, not INTEGER; the cast handles it). The defensive `regexp_replace(... '\.0$')` on CustomerID has never matched (0 hits) and is kept only as a guard.

## Step 3-4 results (metrics layer)

Built: `metrics_definitions.sql` (grain views `v_revenue_lines`, `v_merchandise_lines`, `v_order`, `v_customer_month`, `v_customer_country`, `v_product_description`, `v_data_bounds`; 9 table macros `fn_*`; 5 views `kpi_*`; `chk_metrics`), `metrics_documentation.md`, `tests/test_metrics.py`, `tests/mutation_check_metrics.py`, `verification/readme_figures.py`. `pipeline.py` now also runs the metrics SQL and reports `chk_metrics`.

Design decisions taken while building (all follow the settled design):
- Each KPI is one macro `fn_*(p_from, p_to, p_country)`; the five `kpi_*` views call it with no filters (D5). Parameter names are prefixed `p_` because a parameter called `country` would shadow the column. NULL-default date parameters need an explicit `CAST(... AS DATE)` inside `date_trunc` (DuckDB cannot type a bare NULL there).
- Non-additive tiles (retention pooled rate, AOV mean/median, customer revenue mean/median) have their own tile macros that compute from the grain, never from monthly rows. Revenue and top-product tiles are read directly off their macro (sum, first row).
- Retention (M5/M6/M7): whole calendar months; month M shown only if M+1 exists in the data and lies in the range (range converted to months); the month whose M+1 is the partial final month is flagged and excluded from the pooled tile.
- Customer country (M8): first SALE invoice, else first in-scope line; deterministic tie-break. The flag named `has_sale_in_window` in M9 is implemented as `has_sale_in_range` (computed inside the selected date range, which is the useful meaning under a filter).
- Customer revenue is built from the revenue aggregate with a LEFT JOIN (M9); 10 of the 4,372 customers in the file have no merchandise line and are not in the KPI population (stated in the documentation).
- `other_charges` includes every non-product line, bad-debt adjustments included, so net revenue + other charges equals the sum over all lines (checked in `chk_metrics`).

Evidence:
- `chk_metrics`: 7 fail-level reconciliation and grain checks, all 0; 1 warn (`metric_retention_partial_months_flagged` = 1).
- 16 tests in `tests/test_metrics.py`, all pass: a synthetic dataset with hand-computed answers (skipped month, cancellation-only month, partial month, date-range rule, country fallback, CLV reconciliation, description tie-break) plus the real database against an independent pandas implementation, unfiltered and under three filter combinations.
- The metric tests were mutation-checked: 10 deliberate breaks of the SQL (cancellation counted as a purchase, partial month unflagged, range rule on M instead of M+1, averaged instead of pooled tile, wrong country preference, no cancellation fallback, non-product in AOV, wrong description tie-break, `other_charges` dropped, non-product in products) are each caught. Two vacuous assertions (`... or True`) that I had written in the first draft of the tests were found and replaced before this run.
- Cross-checks against earlier independent numbers: AOV tile 19,773 orders / mean £519.47 / median £302.59 equals profiling Q7e; 22502 ranks 169th at £12,071.37 equals the profiling counterfactual.
- Tile values as built (all from `verification/readme_figures_output.txt`): net revenue £9,753,738.88; pooled retention 39.32% (4,227 of 10,749 over 11 months; partial Nov to Dec 22.29% excluded); AOV mean £519.47 / median £302.59; 4,362 customers, mean £1,890.81 / median £645.68; top product 22423 REGENCY CAKESTAND 3 TIER at £164,762.19 (1.69%).

Open items going into the dashboard: the monthly AOV chart must show the median (P1); the top-10 chart needs no footnote for 22502 (R7); the question list 28-36 referenced for this step was not available to me when building, so those questions are still to be answered against this evidence.

## Step 3-4 verification pass (evidence for the README)

Run against the real database with one-off scripts that are not in the repo (the repo's `tests/` and `verification/` cover the same ground):
- **Five KPI views** each call their macro with no arguments (`metrics_definitions.sql` lines 258-262; the stored view definitions in the database say the same).
- **Reconciliations, both sides:** monthly net revenue over 13 months £9,753,738.88 = staging merchandise sale + cancellation lines £9,753,738.88; net revenue + other charges £9,747,747.934 = raw quantity x price £9,747,747.934; revenue summed over 38 country filters = the unfiltered total (difference 2e-8), and AOV orders over 38 countries 19,773 = 19,773; customer revenue over 4,362 customers £8,247,693.32 = staging in-scope merchandise lines with a customer £8,247,693.32, and the same total summed over the customer-country filter.
- **AOV denominator:** 19,773 = non-cancelled invoices with at least one merchandise sale line. The other 22,061 - 19,773 = 2,288 normal invoices are not orders: 1,336 stock-adjustment-only, 766 zero-price-only, 176 non-product-sale-only, 10 mixes of non-product and zero-price lines. Numerator £10,271,433.06 (gross sales). Mean £519.4676, median £302.59. Without invoice 581483 (80,995 units): mean £510.9733, median £302.585 over 19,772 orders; without both giants: mean £507.0952.
- **Retention, independent query from `raw_retail`** (separate SQL, no staging flags): Mar 2011 973 active / 301 retained, Aug 2011 933 / 423, Dec 2010 884 / 323, all equal to the view. The independent query shares the business rules (non-product list, cancellation prefix), so it tests the implementation, not the rules.
- **Partial month and range end:** Nov -> Dec 2011 is flagged and excluded; the tile is 39.32% over 11 months, and would be 37.05% over 12 if the partial point were included. For a range ending in month M (checked for 2011-06-30, 2011-06-01, 2011-11-30) there is no row starting in M; the last row is M-1 -> M. Caveat: the range is applied to whole calendar months, so the M-1 -> M row uses all of M's activity even if the range ends mid-month.
- **Customer country:** 4,371 customers have a country; 4,338 from a sale, **33 from a cancellation** (26 of them in the customer-revenue KPI). Identical across two runs, equal to an independent pandas implementation, and identical (same md5) after a full rebuild from the spreadsheet.
- **Top products:** 0 ranked rows match any non-product rule (`M` absent); 3,812 rows = 3,812 distinct codes = distinct codes with merchandise revenue, including 640 ranked codes that have several descriptions (code 20713 has 8 and one row). Only 7 `DCGS*` codes are ranked (£398.45, deliberate, R5). Description rule: an independent pandas implementation matches all 3,812 (0 mismatches); recency decided 9 ties; 0 fall back to the code. Where ties are between one-off notes, the rule shows them (e.g. `thrown away`, `damages`); none is in the top 10, and the extent of such notes among ranked codes was not measured (lowercase is not a reliable test: 32 ranked codes have lowercase, mostly legitimate units such as `250g`).
- **Documentation:** all five KPI sections contain the four labelled fields (checked by parsing `metrics_documentation.md`); content quality is a separate question.
- **Revisit items:** R1 duplicates kept flag-only, justified by 0.219% (£21,390.72 over 5,257 lines); R2 `unmarked_return` moot, justified by 0 such lines and 0 of the 1,336 non-C negative-quantity lines priced above zero; R3 outliers left in with a caveat, justified by overall mean £519.47 vs £507.10 (-2.38%) with the median at £302.59, but note the monthly effect (Jan 2011 -11.40%, Dec 2011 -27.28%) was not part of the original reasoning and makes the median companion mandatory on any monthly chart.

## Step 5 results (dashboard)

Built: `app.py` (single Streamlit page), `.streamlit/config.toml` (light theme, viewer toolbar), `fn_revenue_by_country` + `metric_country_revenue_reconciles` in the metrics layer, `tests/test_app.py` (15 tests, headless `AppTest`), `tests/mutation_check_app.py` (10 mutations), `verification/export_dashboard.py` (real server + headless Chrome over DevTools), `dashboard.pdf` and `dashboard_screenshots/` (one unfiltered, one France / Mar-Sep 2011). `requirements.txt` gained `altair`, `pillow`, `websockets`.

Design: the app does no arithmetic. Every number comes from a macro call (`fn_monthly_revenue`, `fn_retention`, `fn_retention_tile`, `fn_aov_tile`, `fn_customer_revenue_tile`, `fn_top_products`, `fn_revenue_by_country`); sums over macro output are done in SQL, and pandas only formats and plots (a test forbids `.groupby`, `.sum`, `.mean`, `.median`, `.agg`, `.merge` in `app.py`). The country table uses the selected dates and ignores the country filter, so every country is listed. Filters can be preset through the URL (`?country=...&from=...&to=...`), which is how the filtered screenshot is reproducible. No monthly AOV chart was built, so the P1 rule (median beside the mean) is met by the AOV tile showing both.

Visual review found defects that no value-based test could: the country table's Share column printed 0.85% for the UK (true 84.71%; the format did not scale), tiles and labels were truncated, money had no thousands separators and one sign was misplaced, the retention x-axis repeated a month on short ranges, and the first screenshot export was a blank page (Chrome's virtual-time shortcut does not wait for Streamlit's websocket; replaced by a DevTools client that waits until all 7 tiles and 3 charts are present). All fixed and re-checked by eye; the numbers are re-verified by the tests.

Evidence: clean-state run in a fresh copy (no `.venv`, no `data/`): fresh virtualenv from `requirements.txt`, `python pipeline.py` (including the UCI download) exits 0, the real server renders in Chrome, 15/15 dashboard tests pass there. All suites on the final state: checks 14/14, metrics 17/17, app 15/15, regression 0 unexpected differences, cross-check 0 mismatches, all three mutation harnesses catch every mutation.

Known limits: the PDF shows the first 10 of 38 country rows (the table scrolls on the live page); the date filter on retention works on whole calendar months; the dashboard is not deployed (step 7 is optional); `.claude/` is untracked and was not added.

## Redundancy review (after Step 6)

Read every file, ran an AST scan for unused imports, functions and constants (none found), and
counted repeated SQL and Python fragments. Changed only what could be proved behaviour-neutral:

- **One definition of "merchandise" in SQL.** The filter `line_type IN ('sale','cancellation') AND NOT is_non_product`
  was written out four times (customer revenue, top products, country table, one metric check). It is now the view
  `v_merchandise_lines`; those four read it. `fn_monthly_revenue` still reads `v_revenue_lines` because it also reports
  the non-product lines as `other_charges`. The matching mutation now weakens the view and must turn three tests red.
- **Removed `country_from_sale`** from `v_customer_country`: no query, test or document read it.
- **One test runner.** The identical `__main__` block in three test files is now `tests/_support.py`.
- **One copy of the R4 candidate query** in `verification/readme_figures.py` (it was pasted into two figures).
- Dead leftovers: an unused `import sys` (two files), an unused variable, an unused parameter.

Proof that no number moved: rebuilt the database and compared 58 queries (every macro under six filter
combinations, every kpi_ view, both check views; 237,159 cells), joined on each query's key. Zero value differences. Both generated
outputs (`readme_figures_output.txt`, `classification_crosscheck_output.txt`) regenerate byte-identical. Tests 14/14,
17/17, 15/15; all three mutation harnesses catch every mutation; regression diff 0 problems.

**Found, not fixed (needs a decision): P6.** `revenue_rank` in `fn_top_products` ranks on a floating-point sum, so
products whose true revenue is equal can swap ranks between builds. Two fresh builds of the ORIGINAL SQL disagree on
278 rank values; the top-10 list is unaffected (it orders by revenue, then code). Fix if wanted: rank on `ROUND(net_revenue, 2)`.

**Left on purpose** (looks redundant, is not): the pandas and SQL re-implementations of the classification and the KPIs
(`verification/classification_crosscheck.py`, the inline logic in `profile_data.py`, the pandas side of `tests/test_metrics.py`)
are independent checks, so removing them would remove the evidence. `dashboard_screenshots/*.png` are the pages of
`dashboard.pdf`, kept because they open directly on GitHub.

## For the README (step 6): all four items are in README.md

- One line on the country table: the PDF shows only the top 10 of 38 country rows; the full table is in the live app and in the SQL macro `fn_revenue_by_country`.
- `--source` accepts only a file with exactly 541,909 rows (R9).
- Refresh: rerun `python pipeline.py`, then reload the page; no app restart is needed. Tested by rebuilding the database underneath a running app session (no error, same tiles). The caches are keyed by the database file's modification time. Caveat: tested in-process with Streamlit's `AppTest`, not in a live browser session.
- Every percentage comes from `verification/readme_figures_output.txt`.

## Walkthrough notes: how AI-generated work was supervised

Eight incidents, grouped by failure mode. Each says how it was actually caught, because the catching method differed.

**A. Checks that could not fail (they reported a pass whatever the input)**
1. `tail` exit code (Step 1-2 negative tests): the first bad-path test printed `exit=0`, which was `tail`'s exit status, not Python's. Caught by noticing the number contradicted the error message just printed; rerun capturing Python's own code (1).
2. `head -n -1` (profiling follow-up): macOS `head` rejects a negative count, so both sides of the diff were empty and "sections unchanged" printed. Caught by the error text in the output; redone with a plain diff.
3. `or True` assertions (three: two in the first draft of the metric tests, one in the first draft of the country test): caught by re-reading the tests after unrelated failures and by the mutation harness; replaced with exact hand-computed expectations.
4. The blank dashboard export that reported success: caught by the file size (16 KB) and by opening the image; the exporter now waits until all tiles and charts exist.

**B. Checks that could fail but passed for the wrong reason**
5. The truncation test passed only because the override check happened to fail; the real row-count guard was a warning. Caught by the candidate's review of the evidence; fixed by R9 and a test that isolates the guard.
6. The NULL test stayed green with the SQL `COALESCE` removed, because the Python guard covered for it. Caught by mutation testing.
7. A claim that lowercase and uppercase code variants had identical descriptions rested on `ANY_VALUE` picks that changed between runs. Caught by comparing two runs; the claim was withdrawn and R6 rests on the F4 test.

**C. A check that did not exist**
8. The country table's Share column showed 0.85% for the UK (true 84.71%) while 15 tests passed: they verified values, never what is displayed. Caught only by looking at the rendered page.

Not an incident, but a limit of the method: the end-to-end test that runs `pipeline.py` as a subprocess showed "still green" under the in-process mutation harness. The test was not vacuous (it went red when the real file was mutated); the harness simply could not reach it.

How each kind was found: suspicious output read critically (1, 2, 4), re-reading code (3), human review of evidence (5), mutation testing of the tests (6), comparing repeated runs (7), looking at the output as a user would (8). No single method found them all.

## AI usage

- Claude Code used as a scoping sounding board (Phase 1) and for step-by-step implementation (Phase 2), under a workflow where I made the scope and design decisions and reviewed each step before the next.
- Staging SQL was drafted outside DuckDB and has not yet been run; it is treated as unverified until step 1-2 executes it.
- Facts recalled from memory (cancellation count, share of rows/revenue without a customer, non-product stock codes) are treated as hypotheses until profiling confirms them.
