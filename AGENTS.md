# Engineering agreement

Forever Economy reads local WoW Forever exports and produces evidence for a player making manual decisions.

- Target Python 3.12. Keep ingest and reporting offline. Use the standard library for parsers, SQLite, CSV and arithmetic. Pin tooling and any required platform data.
- Inspect original bytes and source versions before normalizing a new field. Extend FORMAT_NOTES.md with reproducible observations, uncertainty and source references. Record calculation or selection changes in DECISIONS.md.
- Treat exports as untrusted data. Keep explicit grammar and size, nesting and count limits. Preserve binary strings until a field requires text. Reject malformed structures with source context. Never interpret Lua, JavaScript or commands from an export.
- Keep currency as integer copper. Document rounding, denominator, scope and cost basis for every derived financial metric. Represent missing evidence explicitly.
- Add schema changes as ordered migrations. Preserve source hashes, field paths, item variants, original bytes and old observations. Test rollback, repeated imports, overlap and selection across multiple captures.
- Keep personal exports, SQLite files and individual account reports under ignored data/. Use synthetic examples in tracked files. Never publish counterparties or account IDs in reports.
- Run the public tests, private regression when the supplied fixtures are available, Ruff and mypy using the commands in README.md. A parser change needs a regression that can fail on the old behavior.
- Keep game writes, input automation and network collection outside this application. Build recommendation logic only from verified Forever evidence.

Before pushing, inspect the outgoing commits, including fixtures, documentation and commit metadata. Keep account-specific assertions and report baselines under ignored data/. Publish only synthetic examples.
