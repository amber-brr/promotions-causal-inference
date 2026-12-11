"""
Find the mass sends and build the analysis table (report Sections 3.1 and 4.2).

Run:    uv run scripts/build_analysis.py
"""
from common import ANALYSIS, CLEAN, RESULTS, Run, database

SAMPLE_PCT = 100            # % of customers kept (hash of customer_id); lower it for quick test runs
MIN_POOL = 1000             # skip days with fewer approved customers without a first purchase
SPIKE_PCT = 5               # mass-send day: >= 5% of them promoted (no day falls between 2% and 5%)
CAMPAIGN_GAP_DAYS = 7       # mass-send days at most this many days apart form one campaign
CONTROL_OFFSETS = [-21, -14, -7]   # control days: same weekday, 1-3 weeks before the send
QUIET_DAYS = 7              # a control day needs no other mass-send day within this many days
HORIZON_HOURS = 168         # Y: first purchase within 7 days (cut short if the next mass-send day comes sooner)
ACTIVITY_DAYS = 60          # eligibility: a customer-initiated event in the last 60 days
DATA_END_CT = "2023-01-31 18:00:00"   # clean.py drops events from 2023-02-01 00:00 UTC = 18:00 US Central


def main(con, run):
    sample = f"WHERE hash(customer_id) % 100 < {SAMPLE_PCT}" if SAMPLE_PCT < 100 else ""

    # ---- Inputs ----------------------------------------------------------------------------------
    run.step("1. Load events", f"""
        CREATE TABLE ev AS
        SELECT customer_id, event_name, stage, milestone, ct(ts) AS ts,
               -- customer-initiated: discovery, application and shopping events, excluding credit decisions
               (stage IN ('Discover', 'Apply for Credit', 'First Purchase') AND milestone IS NULL
                AND event_name NOT LIKE '%declin%' AND event_name NOT LIKE '%pending%') AS is_activity,
               (stage = 'First Purchase' AND milestone IS NULL) AS is_shopping   -- browse, cart, checkout
        FROM '{CLEAN / 'events.parquet'}' {sample}
    """, "ev", {"activity_events": "SELECT event_name, count(*) AS n FROM ev WHERE is_activity GROUP BY 1 ORDER BY 2 DESC"})

    run.step("2. One row per journey, with pre-approval covariates", f"""
        CREATE TABLE jr AS
        SELECT j.customer_id, ct(j.approved_ts) AS approved, ct(j.first_purchase_ts) AS purchased,
               e.shipped, e.first_stage, e.phone_application
        FROM '{CLEAN / 'journeys.parquet'}' j
        JOIN (SELECT customer_id,
                     min(ts) FILTER (WHERE milestone = 6)                 AS shipped,
                     arg_min(stage, ts)                                   AS first_stage,
                     bool_or(milestone = 1 AND event_name LIKE '%phone%') AS phone_application
              FROM ev GROUP BY 1) e USING (customer_id)
    """, "jr")

    run.step("3. Daily activity per customer", """
        CREATE TABLE daily AS
        SELECT customer_id, ts::DATE AS day,
               count(*) FILTER (WHERE is_activity)       AS n_activity,
               count(*) FILTER (WHERE is_shopping)       AS n_shopping,
               bool_or(event_name = 'promotion_created') AS promoted
        FROM ev GROUP BY ALL
        HAVING n_activity > 0 OR promoted
    """, "daily")

    # ---- Mass sends ------------------------------------------------------------------------------
    # Pool: approved customers without a first purchase, from the day after approval to the day of purchase
    run.step("4. Daily promotion rate and mass-send days", f"""
        CREATE TABLE rate AS
        WITH days AS (SELECT unnest(generate_series(DATE '2021-02-01', DATE '2023-01-30', INTERVAL 1 DAY))::DATE AS day),
        flows AS (SELECT approved::DATE + 1 AS day, 1 AS change FROM jr
                  UNION ALL SELECT purchased::DATE + 1, -1 FROM jr WHERE purchased IS NOT NULL),
        pool AS (SELECT days.day, sum(coalesce(sum(f.change), 0)) OVER (ORDER BY days.day) AS pool
                 FROM days LEFT JOIN flows f USING (day) GROUP BY days.day),
        promo AS (SELECT d.day, count(*) AS promoted FROM daily d JOIN jr USING (customer_id)
                  WHERE d.promoted AND jr.approved::DATE < d.day AND (jr.purchased IS NULL OR jr.purchased::DATE >= d.day)
                  GROUP BY 1)
        SELECT day, pool, coalesce(promoted, 0) AS promoted, 100 * coalesce(promoted, 0) / pool AS pct
        FROM pool LEFT JOIN promo USING (day) WHERE pool >= {MIN_POOL};
        CREATE TABLE spikes AS SELECT * FROM rate WHERE pct >= {SPIKE_PCT}
    """, "spikes", {
        "days": f"""SELECT count(*) AS days, count(*) FILTER (WHERE pct < 2) AS below_2_pct,
                           count(*) FILTER (WHERE pct >= 2 AND pct < {SPIKE_PCT}) AS from_2_to_{SPIKE_PCT}_pct,
                           count(*) FILTER (WHERE pct >= {SPIKE_PCT}) AS mass_send_days FROM rate""",
        "mass_send_days": "SELECT day, pool, promoted, round(pct, 2) AS pct FROM spikes ORDER BY day"})

    # Campaign: mass-send days <= 7 days apart. t = first hour on the first day with >= half the peak hour's
    # promotions. Horizon = 7 days, cut at midnight before the next mass-send day if that comes sooner.
    run.step("5. Mass-send campaigns and send times", f"""
        CREATE TABLE sends AS
        WITH gaps AS (SELECT day, day - lag(day) OVER (ORDER BY day) AS gap FROM spikes),
        ep AS (SELECT day, sum((gap IS NULL OR gap > {CAMPAIGN_GAP_DAYS})::INT) OVER (ORDER BY day)::INT AS episode
               FROM gaps),
        first_days AS (SELECT episode, min(day) AS day, max(day) AS last_spike_day, count(*) AS spike_days
                       FROM ep GROUP BY 1),
        hourly AS (SELECT f.episode, date_trunc('hour', e.ts) AS hour, count(*) AS n
                   FROM first_days f JOIN ev e ON e.ts::DATE = f.day AND e.event_name = 'promotion_created'
                   GROUP BY ALL),
        send_time AS (SELECT episode, min(hour) FILTER (WHERE n >= peak / 2) AS t
                      FROM (SELECT *, max(n) OVER (PARTITION BY episode) AS peak FROM hourly) GROUP BY 1)
        SELECT f.*, s.t,
               least({HORIZON_HOURS}, date_diff('hour', s.t,
                     (SELECT min(day) FROM spikes WHERE day > f.day)::TIMESTAMP)) AS horizon_hours
        FROM first_days f JOIN send_time s USING (episode)
        WHERE s.t + INTERVAL 60 DAY <= TIMESTAMP '{DATA_END_CT}'
    """, "sends")

    # ---- Reference days --------------------------------------------------------------------------
    # Controls: same weekday 1-3 weeks before a send, same clock time and horizon, no other mass-send day
    # within 7 days. Only before the send: afterward, customers who responded have already left the pool.
    # A day near two sends is assigned to the closer one.
    run.step("6. Reference days (sends and controls)", f"""
        CREATE TABLE refs AS
        WITH ctrl AS (
            SELECT s.episode, s.day + o AS day, s.day::TIMESTAMP + o * INTERVAL 1 DAY + (s.t - s.day::TIMESTAMP) AS t,
                   s.horizon_hours
            FROM sends s, unnest({CONTROL_OFFSETS}) AS u(o)
            WHERE NOT EXISTS (SELECT 1 FROM spikes p WHERE abs(p.day - (s.day + o)) <= {QUIET_DAYS} AND p.day <> s.day)
            QUALIFY row_number() OVER (PARTITION BY s.day + o ORDER BY abs(o), s.episode) = 1
        )
        SELECT row_number() OVER (ORDER BY day) AS ref_id, *
        FROM (SELECT episode, day, t, horizon_hours, 1 AS z FROM sends
              UNION ALL
              SELECT episode, day, t, horizon_hours, 0 FROM ctrl WHERE t + INTERVAL 60 DAY <= TIMESTAMP '{DATA_END_CT}')
    """, "refs", {"ref_days_by_z": "SELECT z, count(*) AS ref_days FROM refs GROUP BY 1 ORDER BY 1"})

    # ---- Analysis table --------------------------------------------------------------------------
    # Covariates use whole days before the reference day only, so nothing after t can leak in
    run.step("7. Eligible customers and history covariates", f"""
        CREATE TABLE hist AS
        SELECT r.ref_id, d.customer_id,
               sum(d.n_activity)                                                  AS n_activity_60d,
               coalesce(sum(d.n_shopping) FILTER (WHERE d.day >= r.day - 7), 0)   AS n_shopping_7d,
               coalesce(sum(d.n_shopping) FILTER (WHERE d.day >= r.day - 30), 0)  AS n_shopping_30d,
               count(*) FILTER (WHERE d.promoted)                                 AS promo_days_60d,
               r.day - max(d.day) FILTER (WHERE d.n_activity > 0)                 AS days_since_active
        FROM refs r JOIN daily d ON d.day BETWEEN r.day - {ACTIVITY_DAYS} AND r.day - 1
        GROUP BY r.ref_id, r.day, d.customer_id
        HAVING sum(d.n_activity) > 0
    """, "hist")

    run.step("8. Treatment, outcomes and final table", """
        CREATE TABLE analysis AS
        WITH base AS (
            SELECT r.ref_id, r.episode, r.z, r.day AS ref_day, r.t, r.horizon_hours, h.customer_id,
                   jr.purchased, jr.shipped,
                   date_diff('day', jr.approved, r.t) AS days_since_approval,
                   h.days_since_active, h.n_activity_60d, h.n_shopping_7d, h.n_shopping_30d, h.promo_days_60d,
                   jr.first_stage, jr.phone_application
            FROM hist h JOIN refs r USING (ref_id) JOIN jr USING (customer_id)
            WHERE jr.approved < r.t AND (jr.purchased IS NULL OR jr.purchased >= r.t)
        ),
        promo AS (   -- X: a promotion within 24 hours of t
            SELECT DISTINCT r.ref_id, e.customer_id
            FROM refs r JOIN ev e ON e.event_name = 'promotion_created' AND e.ts >= r.t AND e.ts < r.t + INTERVAL 24 HOUR
        )
        SELECT b.* EXCLUDE (purchased, shipped),
               (p.customer_id IS NOT NULL)::INT                               AS x,
               coalesce(b.purchased < b.t + to_hours(b.horizon_hours), false)::INT AS y,
               coalesce(b.shipped < b.t + INTERVAL 60 DAY, false)::INT        AS y60
        FROM base b LEFT JOIN promo p USING (ref_id, customer_id)
    """, "analysis", {"customers": "SELECT count(DISTINCT customer_id) FROM analysis"})

    run.check("one row per customer per reference day",
              "SELECT ref_id, customer_id FROM analysis GROUP BY ALL HAVING count(*) > 1")
    run.check("no missing treatment or outcomes", "SELECT * FROM analysis WHERE x IS NULL OR y IS NULL OR y60 IS NULL")
    run.check("history covariates end before the reference day",
              "SELECT * FROM analysis WHERE days_since_active < 1 OR days_since_active > 60")

    run.step("9. First stage by reference day", """
        CREATE TABLE first_stage AS
        SELECT ref_id, episode, z, ref_day, t, count(*) AS eligible,
               round(100 * avg(x), 2) AS pct_promoted, round(100 * avg(y), 2) AS pct_purchased
        FROM analysis GROUP BY ALL
    """, "first_stage", {"overall": """
        SELECT z, count(*) AS rows, round(100 * avg(x), 2) AS pct_promoted,
               round(100 * avg(y), 2) AS pct_purchased_7d, round(100 * avg(y60), 2) AS pct_shipped_60d
        FROM analysis GROUP BY 1 ORDER BY 1"""})

    run.write("FROM analysis", ANALYSIS / "analysis_table.parquet")
    run.write("FROM rate ORDER BY day", RESULTS / "daily_promotion_rate.csv")
    run.write("FROM sends ORDER BY episode", RESULTS / "sends.csv")
    run.write("FROM refs ORDER BY ref_id", RESULTS / "ref_days.csv")
    run.write("FROM first_stage ORDER BY ref_day", RESULTS / "first_stage.csv")


if __name__ == "__main__":
    settings = {k: v for k, v in globals().items() if k.isupper() and isinstance(v, (int, str, list))}
    with database(memory_limit="4GB") as con, Run("build_analysis", con, **settings) as run:
        main(con, run)
