CREATE TABLE item_caches (
    import_hash TEXT PRIMARY KEY REFERENCES imports(hash),
    version TEXT NOT NULL, build TEXT, error TEXT
) STRICT;
CREATE TABLE item_metadata (
    import_hash TEXT NOT NULL REFERENCES item_caches(import_hash),
    item TEXT NOT NULL, name TEXT NOT NULL, item_level INTEGER, min_level INTEGER,
    max_stack INTEGER, vendor_sell INTEGER, inventory_slot INTEGER, texture INTEGER,
    class_id INTEGER, subclass_id INTEGER, quality INTEGER, bind_on_pickup INTEGER,
    crafting_reagent INTEGER, expansion INTEGER, crafted_quality INTEGER,
    PRIMARY KEY(import_hash,item)
) STRICT, WITHOUT ROWID;
