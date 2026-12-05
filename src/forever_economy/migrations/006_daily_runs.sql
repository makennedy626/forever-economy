CREATE TABLE daily_runs (
    run_id TEXT PRIMARY KEY, as_of INTEGER NOT NULL, inventory_hash TEXT NOT NULL REFERENCES imports(hash),
    report TEXT NOT NULL
) STRICT;
CREATE INDEX daily_runs_time ON daily_runs(as_of,run_id);
