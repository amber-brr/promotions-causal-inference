"""
Clean the Fingerhut event log (report Section 2.2).

Run:    uv run scripts/clean.py
"""
from common import CLEAN, RAW_CSV, RAW_PQ, Run, database, load_definitions

WINDOW_START = "2021-02-01"   # earliest approval kept: at least one month of history before approval
DATA_END = "2023-02-01"       # events from this date on are dropped (recording change on 2023-02-07)
FOLLOW_UP_DAYS = 60           # every kept journey is observed this many days after approval


def ids(table):
    return {"counts": f"""SELECT count(DISTINCT (customer_id, account_id)) AS journeys,
                                 count(DISTINCT customer_id) AS customers FROM {table}"""}


def main(con, run):
    if not RAW_PQ.exists():   # one-time conversion: Parquet is much faster to read than CSV
        run.step("0. Convert the raw CSV to Parquet", f"""
            COPY (SELECT customer_id::BIGINT AS customer_id, account_id::BIGINT AS account_id, ed_id::INT AS ed_id,
                         event_name,
                         replace(event_timestamp, 'Z', '')::TIMESTAMP AS ts,   -- UTC
                         journey_steps_until_end::BIGINT AS step               -- Fingerhut's event order
                  FROM read_csv('{RAW_CSV}', types = {{'event_timestamp': 'VARCHAR'}}))
            TO '{RAW_PQ}' (FORMAT parquet, COMPRESSION zstd)
        """)
    load_definitions(con)

    # ---- Events ----------------------------------------------------------------------------------
    run.step("1. Read raw events and fix event names", f"""
        CREATE VIEW raw_events AS
        SELECT customer_id, account_id, ed_id, fix_name(event_name) AS event_name, ts, step FROM '{RAW_PQ}'
    """, "raw_events", ids("raw_events"))

    # Duplicates are matched on ed_id (one per event name, see checks), which uses less memory than names
    run.step("2. Remove exact duplicates (same journey, event and timestamp); add stage and milestone", """
        CREATE TABLE events AS
        WITH dedup AS (SELECT customer_id, account_id, ed_id, ts, any_value(event_name) AS event_name,
                              min(step) AS step
                       FROM raw_events GROUP BY customer_id, account_id, ed_id, ts)
        SELECT customer_id, account_id, ed_id, event_name, defs.stage, defs.milestone, ts, step
        FROM dedup LEFT JOIN defs USING (event_name)
    """, "events", ids("events"))

    run.step("3. Drop events from February 2023 on (recording change)", f"""
        DELETE FROM events WHERE ts >= '{DATA_END}'
    """, "events", ids("events"))

    run.step("4. Drop customers with more than one account activation", """
        DELETE FROM events WHERE customer_id IN (
            SELECT customer_id FROM events WHERE event_name = 'account_activitation'
            GROUP BY customer_id HAVING count(*) > 1)
    """, "events", ids("events"))

    # ---- Journeys (one per customer_id + account_id) ---------------------------------------------
    run.step("5. Build one row per journey", """
        CREATE TABLE journeys AS
        SELECT customer_id, account_id,
               min(ts) FILTER (WHERE milestone = 1)             AS approved_ts,
               min(ts) FILTER (WHERE milestone IN (2, 4, 5, 6)) AS first_purchase_ts,   -- order, downpayment or shipment
               min(ts) FILTER (WHERE milestone = 6)             AS shipped_ts
        FROM events GROUP BY customer_id, account_id
    """, "journeys", ids("journeys"))

    run.step("6. Keep approved journeys", "DELETE FROM journeys WHERE approved_ts IS NULL",
             "journeys", ids("journeys"))

    run.step("7. Keep each customer's first approved journey", """
        CREATE OR REPLACE TABLE journeys AS
        FROM journeys QUALIFY row_number() OVER (PARTITION BY customer_id ORDER BY approved_ts, account_id) = 1
    """, "journeys", ids("journeys"))

    run.step(f"8. Keep journeys approved from {WINDOW_START} with {FOLLOW_UP_DAYS} days of follow-up", f"""
        DELETE FROM journeys
        WHERE approved_ts < '{WINDOW_START}' OR approved_ts >= TIMESTAMP '{DATA_END}' - INTERVAL {FOLLOW_UP_DAYS} DAY
    """, "journeys", ids("journeys"))

    # Same-day purchases are kept: events within one day are not reliably ordered
    run.step("9. Drop journeys with a purchase on a day before approval", """
        DELETE FROM journeys WHERE first_purchase_ts::DATE < approved_ts::DATE
    """, "journeys", ids("journeys"))

    run.step("10. Keep events of kept journeys, up to the first shipment", """
        CREATE OR REPLACE TABLE events AS
        SELECT e.* FROM events e JOIN journeys j USING (customer_id, account_id)
        WHERE j.shipped_ts IS NULL OR e.ts <= j.shipped_ts
    """, "events", ids("events") | {
        # a promotion-day is a journey with at least one promotion on a day (bursts count once)
        "promotion_days": """SELECT count(DISTINCT (customer_id, account_id, ts::DATE)) FROM events
                             WHERE event_name = 'promotion_created'"""})

    # ---- Checks: stop if any rule is broken ------------------------------------------------------
    run.check("each ed_id has one event name (so duplicates can be matched on ed_id)",
              "SELECT ed_id FROM raw_events GROUP BY ed_id HAVING count(DISTINCT event_name) > 1")
    run.check("one journey per customer", "SELECT customer_id FROM journeys GROUP BY customer_id HAVING count(*) > 1")
    run.check("every event name matches the definitions file", "SELECT * FROM events WHERE stage IS NULL")
    run.check("no missing ids or timestamps",
              "SELECT * FROM events WHERE customer_id IS NULL OR account_id IS NULL OR ts IS NULL")
    run.check("every event is before the data end", f"SELECT * FROM events WHERE ts >= '{DATA_END}'")
    run.check("every approval has full follow-up", f"""
        SELECT * FROM journeys
        WHERE approved_ts < '{WINDOW_START}' OR approved_ts + INTERVAL {FOLLOW_UP_DAYS} DAY > '{DATA_END}'""")
    run.check("every event belongs to a kept journey",
              "SELECT * FROM events ANTI JOIN journeys USING (customer_id, account_id)")

    run.write("FROM events ORDER BY customer_id, account_id, ts, step", CLEAN / "events.parquet")
    run.write("FROM journeys ORDER BY customer_id", CLEAN / "journeys.parquet")


if __name__ == "__main__":
    settings = dict(WINDOW_START=WINDOW_START, DATA_END=DATA_END, FOLLOW_UP_DAYS=FOLLOW_UP_DAYS)
    with database(scratch="clean") as con, Run("clean", con, **settings) as run:   # on disk: 65M rows
        main(con, run)
