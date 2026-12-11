"""Shared paths, DuckDB setup and run logging for all scripts."""
import json
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
RAW_CSV, DEFS_CSV, RAW_PQ = RAW / "data.csv", RAW / "event-definitions.csv", RAW / "raw.parquet"
CLEAN = ROOT / "data" / "clean"
ANALYSIS = ROOT / "data" / "analysis"
RESULTS = ROOT / "results"
FIGURES = ROOT / "figures"
CACHE = Path.home() / ".cache" / "fingerhut"   # DuckDB spill files and scratch databases, on the local disk


@contextmanager
def database(memory_limit="2GB", scratch=None):
    """DuckDB connection with the shared macros. With `scratch`, tables are kept in an on-disk database
    in CACHE, for tables too large for memory, which is deleted afterwards."""
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / f"{scratch}.duckdb" if scratch else None
    if path:
        path.unlink(missing_ok=True)
    con = duckdb.connect(str(path) if path else ":memory:")
    try:
        con.execute(f"SET temp_directory = '{CACHE}'; SET memory_limit = '{memory_limit}'; "
                    "SET preserve_insertion_order = false")
        # The log spells some event names differently from the definitions file, e.g. catalog_(mail)
        con.execute("CREATE MACRO fix_name(s) AS replace(replace(replace(s, '(', ''), ')', ''), '-', '_')")
        # Timestamps are UTC; Fingerhut is in Minnesota, so days are defined in US Central time
        con.execute("CREATE MACRO ct(t) AS timezone('America/Chicago', timezone('UTC', t))")
        yield con
    finally:
        con.close()
        if path:
            path.unlink(missing_ok=True)


def load_definitions(con):
    """Table `defs`: event name -> milestone and stage, plus the two events in the log but not in the file."""
    con.execute(f"""
        CREATE TABLE defs AS
        SELECT event_name, milestone_number AS milestone, stage FROM read_csv('{DEFS_CSV}')
        UNION ALL VALUES ('promotion_created', NULL, 'Promotion'), ('campaignemail_clicked', NULL, 'Discover')
    """)


class Run:
    """Run log with settings, timed steps, checks and outputs, saved to results/logs/<name>_log.json
    when the run ends, even if it fails."""

    def __init__(self, name, con=None, **settings):
        self.path = RESULTS / "logs" / f"{name}_log.json"
        self.con = con
        self.log = {"started": datetime.now().isoformat(timespec="seconds"), "status": "running",
                    "settings": settings, "steps": [], "checks": [], "outputs": {}}

    def __enter__(self):
        self.start = self.last = time.perf_counter()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.log["status"] = "succeeded" if exc is None else f"failed: {exc!r}"
        self.log["total_seconds"] = round(time.perf_counter() - self.start, 1)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.log, indent=2, default=str))
        print(f"Log: {self.path.relative_to(ROOT)} ({self.log['status']}, {self.log['total_seconds']} s)")

    def query(self, sql):
        """A small query's result: one value, a dict for one row, or a list of dicts."""
        rel = self.con.sql(sql)
        cols, rows = rel.columns, rel.fetchall()
        if len(cols) == 1 and len(rows) == 1:
            return rows[0][0]
        records = [dict(zip(cols, r)) for r in rows]
        return records[0] if len(records) == 1 else records

    def step(self, label, sql=None, table=None, queries=None, **info):
        """Run `sql`, then log the time taken, the rows in `table`, the results of `queries` (name -> SQL)
        and any other values in `info`."""
        if sql:
            self.con.execute(sql)
        entry = {"step": label, "seconds": round(time.perf_counter() - self.last, 1)}
        if table:
            entry["rows"] = self.query(f"SELECT count(*) FROM {table}")
        entry |= {name: self.query(q) for name, q in (queries or {}).items()} | info
        self.log["steps"].append(entry)
        print(f"{label}: {entry['rows']:,} rows ({entry['seconds']} s)" if table else f"{label} ({entry['seconds']} s)")
        self.last = time.perf_counter()

    def check(self, label, bad_rows_sql):
        """Stop the run if the query returns any rows that break the rule."""
        n = self.query(f"SELECT count(*) FROM ({bad_rows_sql})")
        self.log["checks"].append({"check": label, "passed": n == 0, "bad_rows": n})
        if n:
            raise ValueError(f"Check failed: {label} ({n:,} rows)")
        print(f"Check passed: {label}")

    def write(self, sql, path):
        """Write a query result to Parquet or CSV (by file suffix) and log it."""
        path.parent.mkdir(parents=True, exist_ok=True)
        fmt = "FORMAT parquet, COMPRESSION zstd" if path.suffix == ".parquet" else "FORMAT csv, HEADER"
        self.con.execute(f"COPY ({sql}) TO '{path}' ({fmt})")
        self.output(path, rows=self.query(f"SELECT count(*) FROM ({sql})"))

    def save(self, df, path):
        """Write a pandas DataFrame to CSV and log it."""
        path.parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(path, index=False)
        self.output(path, rows=len(df))

    def output(self, path, rows=None):
        self.log["outputs"][str(path.relative_to(ROOT))] = {"rows": rows, "mb": round(path.stat().st_size / 1e6, 2)}
