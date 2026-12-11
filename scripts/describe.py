"""
Descriptive statistics quoted in report Sections 2 and 3.1, and the data behind Figure 1.

Run:    uv run scripts/describe.py
"""
from common import CLEAN, RAW_PQ, RESULTS, Run, database, load_definitions

WINDOW = ("2021-02", "2023-01")    # months of events kept by clean.py
LAST_SEND = "2022-07-14"           # last mass send
MIN_ACTIVE = 1000                  # skip days with fewer active journeys (the sparse first weeks)


def main(con, run):
    load_definitions(con)
    con.execute(f"CREATE VIEW raw AS FROM '{RAW_PQ}'")

    # ---- Raw log (Sections 2.1 and 2.2) ----------------------------------------------------------
    run.step("1. Raw log overview", queries={"overview": """
        SELECT count(*) AS rows, count(DISTINCT customer_id) AS customers,
               count(DISTINCT (customer_id, account_id)) AS journeys, min(ts) AS first_ts, max(ts) AS last_ts
        FROM raw"""})

    run.step("2. Customers with more than one account", queries={"by_accounts": """
        SELECT n_accounts > 1 AS multiple_accounts, count(*) AS customers,
               round(100 * count(*) / sum(count(*)) OVER (), 2) AS pct_customers, sum(n_accounts) AS journeys,
               round(100 * sum(n_accounts) / sum(sum(n_accounts)) OVER (), 2) AS pct_journeys
        FROM (SELECT customer_id, count(DISTINCT account_id) AS n_accounts FROM raw GROUP BY 1)
        GROUP BY 1 ORDER BY 1"""})

    run.step("3. Exact duplicates per month (Figure 1a)", """
        CREATE TABLE monthly AS
        WITH copies AS (SELECT strftime(ts, '%Y-%m') AS month, count(*) AS n
                        FROM raw GROUP BY customer_id, account_id, ed_id, ts, month)
        SELECT month, sum(n) AS raw_rows, count(*) AS unique_events,
               round(100 * (1 - count(*) / sum(n)), 1) AS pct_duplicates
        FROM copies GROUP BY month
    """, "monthly", {
        "total": """SELECT sum(raw_rows) AS raw_rows, sum(unique_events) AS unique_events,
                           round(100 * (1 - sum(unique_events) / sum(raw_rows)), 1) AS pct_removed FROM monthly""",
        "by_period": f"""
            SELECT CASE WHEN month < '{WINDOW[0]}' THEN '1. before' WHEN month <= '{WINDOW[1]}' THEN '2. window'
                        ELSE '3. after' END AS period,
                   count(*) AS months, median(unique_events) AS median_unique_events,
                   median(pct_duplicates) AS median_pct_duplicates
            FROM monthly GROUP BY 1 ORDER BY 1"""})

    run.step("4. Recording change: daily duplicates around Feb 7, 2023, and by event type in Mar 2023", queries={
        "daily_pct_duplicates": """
            WITH copies AS (SELECT ts::DATE AS day, count(*) AS n FROM raw
                            WHERE ts BETWEEN '2023-01-10' AND '2023-02-20'
                            GROUP BY customer_id, account_id, ed_id, ts, day),
            d AS (SELECT day, 100 * (1 - count(*) / sum(n)) AS pct FROM copies GROUP BY day)
            SELECT day >= DATE '2023-02-07' AS from_feb_7, round(min(pct), 1) AS min_pct, round(max(pct), 1) AS max_pct
            FROM d GROUP BY 1 ORDER BY 1""",
        "pct_duplicates_by_event_mar_2023": """
            SELECT fix_name(event_name) AS event_name, count(*) AS raw_rows,
                   round(100 * (1 - count(DISTINCT (customer_id, account_id, ed_id, ts)) / count(*)), 1) AS pct_duplicates
            FROM raw WHERE ts >= '2023-03-01' AND ts < '2023-04-01' GROUP BY 1 ORDER BY raw_rows DESC"""})

    # ---- Journeys and promotions, before cleaning (Sections 2.1, 2.2 and 3.1) --------------------
    run.step("5. Events without exact duplicates or customers with more than one activation", """
        CREATE TABLE events AS
        WITH dedup AS (SELECT customer_id, account_id, ts, any_value(fix_name(event_name)) AS event_name
                       FROM raw GROUP BY customer_id, account_id, ed_id, ts)
        SELECT d.*, defs.milestone FROM dedup d LEFT JOIN defs USING (event_name)
        WHERE customer_id NOT IN (SELECT customer_id FROM dedup WHERE event_name = 'account_activitation'
                                  GROUP BY 1 HAVING count(*) > 1)
    """, "events")

    run.step("6. Journeys and promotion-days", """
        CREATE TABLE journeys AS
        SELECT customer_id, account_id, min(ts) AS first_ts, max(ts) AS last_ts,
               min(ts) FILTER (WHERE milestone = 1)             AS approved_ts,
               min(ts) FILTER (WHERE milestone IN (2, 4, 5, 6)) AS first_purchase_ts,
               bool_or(milestone = 6)                           AS shipped
        FROM events GROUP BY 1, 2;
        CREATE TABLE promo_days AS   -- bursts of promotion rows count once per journey per day
        SELECT customer_id, account_id, min(ts) AS promo_ts FROM events
        WHERE event_name = 'promotion_created' GROUP BY customer_id, account_id, ts::DATE
    """, "journeys", {"promotion_days": "SELECT count(*) FROM promo_days"})

    run.step("7. When promotion-days occur", queries={"timing": """
        SELECT CASE WHEN j.approved_ts IS NULL OR p.promo_ts < j.approved_ts THEN '1. before approval'
                    WHEN j.first_purchase_ts IS NULL OR p.promo_ts < j.first_purchase_ts
                         THEN '2. approved, no purchase yet'
                    ELSE '3. after first purchase' END AS timing,
               count(*) AS promotion_days, round(100 * count(*) / sum(count(*)) OVER (), 1) AS pct
        FROM promo_days p JOIN journeys j USING (customer_id, account_id) GROUP BY 1 ORDER BY 1"""})

    # Approved journeys with an observed outcome: shipped, or no event in the last 60 days of the log
    run.step("8. Promotions and purchases by months since approval", queries={"by_months_waiting": """
        WITH done AS (SELECT * FROM journeys
                      WHERE approved_ts IS NOT NULL
                        AND (shipped OR last_ts <= (SELECT max(ts) FROM events) - INTERVAL 60 DAY)),
        w AS (SELECT d.customer_id, d.account_id, d.first_purchase_ts,
                     date_diff('day', d.approved_ts, coalesce(d.first_purchase_ts, d.last_ts)) // 30 AS months,
                     count(p.promo_ts) AS promotion_days
              FROM done d LEFT JOIN promo_days p
                ON p.customer_id = d.customer_id AND p.account_id = d.account_id AND p.promo_ts >= d.approved_ts
               AND (d.first_purchase_ts IS NULL OR p.promo_ts < d.first_purchase_ts)
              GROUP BY ALL)
        SELECT least(months, 6) AS months_waiting, count(*) AS journeys,
               round(avg(promotion_days), 1) AS avg_promotion_days,
               round(100 * avg((first_purchase_ts IS NOT NULL)::INT), 1) AS pct_bought
        FROM w GROUP BY 1 ORDER BY 1"""})

    # Active journeys: from the day of their first event to the day of their last event
    run.step("9. Daily % of active journeys promoted (Figure 1b)", f"""
        CREATE TABLE daily AS
        WITH days AS (SELECT unnest(generate_series((SELECT min(first_ts)::DATE FROM journeys),
                                                    (SELECT max(last_ts)::DATE FROM journeys),
                                                    INTERVAL 1 DAY))::DATE AS day),
        flows AS (SELECT first_ts::DATE AS day, 1 AS change FROM journeys
                  UNION ALL SELECT last_ts::DATE + 1, -1 FROM journeys),
        active AS (SELECT days.day, sum(coalesce(sum(f.change), 0)) OVER (ORDER BY days.day) AS active
                   FROM days LEFT JOIN flows f USING (day) GROUP BY days.day),
        promoted AS (SELECT promo_ts::DATE AS day, count(*) AS promoted FROM promo_days GROUP BY 1)
        SELECT day, active, coalesce(promoted, 0) AS promoted, 100 * coalesce(promoted, 0) / active AS pct_promoted
        FROM active LEFT JOIN promoted USING (day) WHERE active >= {MIN_ACTIVE}
    """, "daily", {
        "peak": "SELECT day, round(pct_promoted, 1) AS pct_promoted FROM daily ORDER BY pct_promoted DESC LIMIT 1",
        "median_pct_after_last_send": f"SELECT round(median(pct_promoted), 1) FROM daily WHERE day > '{LAST_SEND}'"})

    # ---- Cleaned journeys (Section 2.1, Outcome) -------------------------------------------------
    run.step("10. Evidence for the first-purchase definition", queries={"by_evidence": f"""
        WITH m AS (SELECT customer_id, bool_or(milestone = 2) AS has_order,
                          bool_or(milestone IN (4, 5, 6)) AS has_later, bool_or(milestone = 3) AS has_activation,
                          bool_or(milestone = 6) AS shipped
                   FROM '{CLEAN / "events.parquet"}' GROUP BY 1)
        SELECT CASE WHEN has_order THEN '1. order logged'
                    WHEN has_later THEN '2. downpayment or shipment, no order logged'
                    WHEN has_activation THEN '3. activation only'
                    ELSE '4. no purchase milestone' END AS evidence,
               count(*) AS journeys, round(100 * avg(shipped::INT), 1) AS pct_shipped
        FROM m GROUP BY 1 ORDER BY 1"""})

    run.write("FROM monthly ORDER BY month", RESULTS / "monthly_duplicates.csv")
    run.write("FROM daily ORDER BY day", RESULTS / "daily_promotions.csv")


if __name__ == "__main__":
    settings = dict(WINDOW=WINDOW, LAST_SEND=LAST_SEND, MIN_ACTIVE=MIN_ACTIVE)
    with database(scratch="describe") as con, Run("describe", con, **settings) as run:   # on disk: 57M rows
        main(con, run)
