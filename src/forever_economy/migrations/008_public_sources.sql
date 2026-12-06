CREATE TABLE public_sources (
    url TEXT PRIMARY KEY,
    import_hash TEXT NOT NULL REFERENCES imports(hash),
    checked_at INTEGER NOT NULL,
    etag TEXT,
    modified TEXT
) STRICT, WITHOUT ROWID;
