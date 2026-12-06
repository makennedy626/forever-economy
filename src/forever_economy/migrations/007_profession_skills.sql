CREATE TABLE profession_skills (
    import_hash TEXT NOT NULL REFERENCES imports(hash),
    field_path TEXT NOT NULL,
    profession TEXT NOT NULL,
    level INTEGER,
    cap INTEGER,
    issue TEXT,
    PRIMARY KEY(import_hash, field_path, profession)
) STRICT, WITHOUT ROWID;
