CREATE TABLE recipe_books (
    import_hash TEXT NOT NULL REFERENCES imports(hash), scope TEXT NOT NULL,
    field_path TEXT NOT NULL, error TEXT,
    PRIMARY KEY(import_hash, scope)
) STRICT, WITHOUT ROWID;
CREATE TABLE recipes (
    import_hash TEXT NOT NULL, scope TEXT NOT NULL, craft TEXT NOT NULL,
    name TEXT NOT NULL, profession TEXT NOT NULL, output TEXT NOT NULL,
    midpoint_units INTEGER NOT NULL CHECK(midpoint_units>0),
    cooldown INTEGER NOT NULL CHECK(cooldown IN (0,1)),
    PRIMARY KEY(import_hash,scope,craft),
    FOREIGN KEY(import_hash,scope) REFERENCES recipe_books
) STRICT, WITHOUT ROWID;
CREATE TABLE recipe_inputs (
    import_hash TEXT NOT NULL, scope TEXT NOT NULL, craft TEXT NOT NULL,
    reagent TEXT NOT NULL, units INTEGER NOT NULL CHECK(units>0),
    PRIMARY KEY(import_hash,scope,craft,reagent),
    FOREIGN KEY(import_hash,scope,craft) REFERENCES recipes
) STRICT, WITHOUT ROWID;
CREATE TABLE recipe_owners (
    import_hash TEXT NOT NULL, scope TEXT NOT NULL, craft TEXT NOT NULL, crafter TEXT NOT NULL,
    PRIMARY KEY(import_hash,scope,craft,crafter),
    FOREIGN KEY(import_hash,scope,craft) REFERENCES recipes
) STRICT, WITHOUT ROWID;
