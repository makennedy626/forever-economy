CREATE TABLE journal_lots (
    snapshot INTEGER NOT NULL REFERENCES snapshots(id),
    item INTEGER NOT NULL CHECK(item>0),
    stack INTEGER NOT NULL CHECK(stack>0),
    buyout INTEGER NOT NULL CHECK(buyout>0),
    listings INTEGER NOT NULL CHECK(listings>0),
    PRIMARY KEY(snapshot,item,stack,buyout)
) STRICT, WITHOUT ROWID;
