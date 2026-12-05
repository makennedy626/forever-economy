CREATE TABLE activity (
    start INTEGER PRIMARY KEY CHECK(start>=0), finish INTEGER NOT NULL CHECK(finish>start),
    category TEXT NOT NULL
) STRICT;
