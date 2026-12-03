Every figure quoted in README.md and metrics_documentation.md comes from this file.

=== T1 monthly revenue, whole period (GBP) ===
 gross_sales  cancellations  net_revenue  other_charges  all_lines_total
 10271433.06     -517694.18   9753738.88       -5990.95       9747747.93

=== T2 retention tile (pooled, partial month excluded) ===
 pooled_retention_rate  months_included  customers_at_risk  customers_retained  months_excluded_as_partial
                0.3932               11            10749.0              4227.0                           1

=== T2b monthly retention range and the partial point ===
 min_rate  max_rate  partial_nov_to_dec_rate
   0.3094    0.4534                   0.2229

=== T3 AOV tile ===
 orders  mean_order_value  median_order_value
  19773          519.4676              302.59

=== T4 customer revenue tile ===
 customers  total_net_revenue  mean_revenue_per_customer  median_revenue_per_customer  customers_without_a_sale_in_range
      4362         8247693.32                    1890.81                       645.68                                 28

=== T5 top product ===
stock_code              description  net_revenue  share_of_net_revenue
     22423 REGENCY CAKESTAND 3 TIER    164762.19                0.0169

=== P2a duplicate sensitivity (merchandise net revenue, after the R7 override) ===
 net_revenue_with_duplicates  net_revenue_without_duplicates  duplicate_share_pct  duplicate_lines
                  9753738.88                      9732348.16                0.219             5257

=== P2b the R7 override as a share of merchandise net revenue ===
 override_amount  net_after  net_before  pct_of_net_before_override  pct_of_net_after_override
         38970.0 9753738.88  9792708.88                       0.398                        0.4

=== P2c the 9 unverified amount-matched candidates (R4): total and share of merchandise net revenue ===
 candidates  candidates_total_abs  pct_of_merch_net  all_nonproduct_credits_over_1000_with_customer  all_total_abs
          9              22781.13             0.234                                              24       64043.06

=== P2d customer-less share of sales (CLV caveat, decision R8) ===
 pct_of_gross_sales_no_customer  pct_of_merch_gross_sales_no_customer
                          16.37                                  14.7

=== P2e rows without a customer id ===
 rows_without_customer   rows  pct_of_rows
                135080 541909        24.93

=== P2f customers in the data vs customers in the customer-revenue KPI ===
 customers_in_data  customers_in_kpi  customers_with_no_merchandise_line
              4372              4362                                  10

=== P2f-detail: what those customers' lines are ===
   line_type  is_non_product  lines  customers
cancellation            True      9          8
        sale            True      2          2
  zero_price           False      1          1

=== P1 AOV per month with and without the two giant fully reversed invoices (581483, 541431) ===
     month  orders  giant_orders_in_month  mean_all  mean_excl  pct_change_if_excluded  median_all
2010-12-01    1550                      0    501.89     501.89                    0.00      256.28
2011-01-01    1081                      1    621.58     550.69                  -11.40      305.60
2011-02-01    1093                      0    465.59     465.59                    0.00      303.22
2011-03-01    1440                      0    480.04     480.04                    0.00      294.60
2011-04-01    1235                      0    417.99     417.99                    0.00      300.25
2011-05-01    1668                      0    444.36     444.36                    0.00      304.69
2011-06-01    1525                      0    484.43     484.43                    0.00      284.85
2011-07-01    1452                      0    474.77     474.77                    0.00      301.64
2011-08-01    1339                      0    541.83     541.83                    0.00      306.00
2011-09-01    1818                      0    566.82     566.82                    0.00      323.86
2011-10-01    2005                      0    551.96     551.96                    0.00      313.48
2011-11-01    2751                      0    529.90     529.90                    0.00      298.78
2011-12-01     816                      1    754.28     548.50                  -27.28      296.54

=== P1b overall (all months) ===
 mean_all  mean_excl  pct_change_if_excluded  median_all  median_excl
   519.47      507.1                   -2.38      302.59       302.58

=== P1c the two giant orders ===
invoice_no invoice_date        country customer_id  order_value
    581483   2011-12-09 United Kingdom       16446     168469.6
    541431   2011-01-18 United Kingdom       12346      77183.6

=== P2g non-product judgment calls and the DCGS codes (decision R5), GBP ===
                 group_name  codes  lines  total_amount
DCGS* (kept as merchandise)     16     45        398.45
            GIFT_* vouchers      5     34        685.81
                       PADS      1      4          0.00

=== P2h the 9 candidates by customer (how concentrated they are) ===
customer_id  candidate_lines  total_abs
      12744                5   11757.00
      12539                1    1715.85
      12669                1    1136.30
      12757                1    1241.98
      16029                1    6930.00

=== P3 revenue by country: share of merchandise net revenue (the dashboard table's Share column) ===
       country  net_revenue  share_of_net_revenue
United Kingdom   8262748.28                0.8471
   Netherlands    283479.54                0.0291
          EIRE    259663.46                0.0266
