CREATE TABLE imports (
    hash TEXT PRIMARY KEY, path TEXT NOT NULL, source TEXT NOT NULL, size INTEGER NOT NULL,
    parser_version INTEGER NOT NULL, status TEXT NOT NULL CHECK(status IN ('accepted','failed')),
    error TEXT, original BLOB NOT NULL
) STRICT;
CREATE TABLE snapshots (
    id INTEGER PRIMARY KEY, import_hash TEXT NOT NULL REFERENCES imports(hash),
    dataset TEXT NOT NULL, scope TEXT NOT NULL, epoch INTEGER, records INTEGER NOT NULL,
    info TEXT NOT NULL DEFAULT '{}', UNIQUE(import_hash,dataset,scope)
) STRICT;
CREATE INDEX snapshot_time ON snapshots(dataset,scope,epoch);
CREATE TABLE prices (
    snapshot INTEGER NOT NULL REFERENCES snapshots(id), item TEXT NOT NULL,
    metric TEXT NOT NULL, value INTEGER NOT NULL CHECK(value>=0),
    PRIMARY KEY(snapshot,item,metric)
) STRICT, WITHOUT ROWID;
CREATE TABLE balances (
    snapshot INTEGER NOT NULL REFERENCES snapshots(id), owner TEXT NOT NULL, character TEXT NOT NULL,
    realm TEXT NOT NULL, faction TEXT NOT NULL, copper INTEGER CHECK(copper>=0),
    PRIMARY KEY(snapshot,owner)
) STRICT, WITHOUT ROWID;
CREATE TABLE inventory (
    snapshot INTEGER NOT NULL REFERENCES snapshots(id), owner TEXT NOT NULL, location TEXT NOT NULL,
    slot TEXT NOT NULL, item_id INTEGER NOT NULL, variant TEXT, link TEXT, units INTEGER NOT NULL CHECK(units>0),
    bound INTEGER CHECK(bound IN (0,1)), PRIMARY KEY(snapshot,owner,location,slot)
) STRICT, WITHOUT ROWID;
CREATE TABLE events (
    snapshot INTEGER NOT NULL REFERENCES snapshots(id), fingerprint TEXT NOT NULL, occurrence INTEGER NOT NULL,
    kind TEXT NOT NULL, epoch INTEGER NOT NULL, item TEXT, stack INTEGER, units INTEGER,
    amount INTEGER, player TEXT NOT NULL, other TEXT, source TEXT,
    PRIMARY KEY(snapshot,fingerprint,occurrence)
) STRICT, WITHOUT ROWID;
CREATE TABLE scan_items (
    snapshot INTEGER NOT NULL REFERENCES snapshots(id), item INTEGER NOT NULL, min_unit INTEGER,
    avg_unit INTEGER, median INTEGER, quantity INTEGER NOT NULL, listings INTEGER,
    ladder TEXT, issue TEXT, PRIMARY KEY(snapshot,item)
) STRICT, WITHOUT ROWID;
CREATE VIEW latest AS
SELECT * FROM (SELECT s.*, ROW_NUMBER() OVER (
    PARTITION BY dataset,scope ORDER BY epoch DESC,import_hash ASC
) AS rank, COUNT(*) OVER (PARTITION BY dataset,scope,epoch) AS tied
FROM snapshots s) WHERE rank=1;
