# Forever Economy

An offline Python 3.12 CLI for reconciling WoW Forever character cash, inventory, recorded trades and market observations. The player executes all game actions manually.

## Run locally

Use Python 3.12 with SQLite 3.38+ and IANA time-zone data. Windows installations use the pinned tzdata package. The command below installs the project and its development tools into an isolated environment. Installation can use a local wheelhouse. Ingest and reports need no network access.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pip install --no-build-isolation .
forever-economy ingest data/inbox
forever-economy account
forever-economy inventory --format json
forever-economy ledger
forever-economy status
forever-economy report
```

Invoke `.venv/bin/forever-economy` without activating the environment. In PowerShell use `.venv\Scripts\Activate.ps1` after creating the environment with `py -3.12 -m venv .venv`.

## Automatic refresh for Forever US Normal-Horde

Copy config.example.toml to the ignored config.toml and set `armory = true` and `prices = true` under `[sync]`. The optional companion imports your configured local files, looks up Horde characters from the selected Syndicator roster on Blizzard’s public Armory and collects TSM’s public realm and regional item prices. It prints the report in the same command.

```sh
forever-sync
forever-sync --minutes 10
forever-sync --format json
```

Each run refreshes eligible sources on demand. The companion uses HTTPS without credentials. Blizzard receives the character slugs. TSM receives the public US realm and region paths. No addon files are uploaded. Successful checks are cached for an hour for profiles and four hours for price files. Data age uses the embedded observation time. The companion reports source failures on stderr, keeps successful imports and returns a nonzero exit status for a partial refresh. Run it again later to retry failed sources.

Use `[sync].saved_variables` to read your account’s SavedVariables folder directly and `[sync].app_data` for the TSM AppHelper file when they are accessible on the same computer. See the example config for paths. Read after logout or a normal reload. Local addon files supply private inventory, accounting, profession records, exact stacks and current local depth. The public feeds cover base-item prices. Native AppData adds auction counts and variants. If several untimed captures exist, pass `--inventory-hash` and, for daily planning, `--cache-hash`.

[Pricing data from TradeSkillMaster](https://tradeskillmaster.com). See the [public feed documentation and usage terms](https://tradeskillmaster.com/public-data).

## Offline import

Place the available exports in the inbox after logout or a normal reload. The importer accepts AppData, Auctionator, CraftersJournal, Syndicator, TradeSkillMaster and optional saved Armory pages. The importer recognizes numbered download suffixes. Pass individual paths or folders to ingest. An unsupported explicit filename produces an error. A folder import ignores unrelated files. Use a separate database per account and game installation.

```sh
forever-economy --config config.example.toml ingest
forever-economy --db data/economy.sqlite report --format json
mkdir -p data/reports
forever-economy report > data/reports/account-ledger-market.md
forever-economy report --format json > data/reports/account-ledger-market.json
```

Global options precede the command. Config paths resolve relative to the TOML file. Report commands open SQLite read-only. All five report commands support Markdown and JSON. The combined report includes the source manifest, price timestamps, diagnostic ladders, evidence for the ledger and supplementary Armory observations.

## What the first milestone delivers

| Component | Evidence available |
| --- | --- |
| Syndicator v2 | Character cash and occupied slots by owner, location and path. Raw hyperlinks preserve variant information. Binding can be true, false or unknown. |
| TSM accounting | Six realm CSV kinds, occurrence-aware overlap handling, matched purchase costs, paired transfers, postage and sales with unknown basis. |
| TSM AppData | Seven scoped market datasets including an empty commodity dataset, plus app-sync metadata. Numeric tokens use base 32. |
| Auctionator v8 | Complete structural decode of the supplied history chunks, record and variant counts, browse and replicate times, and a Copper Rod spot check. |
| Crafter's Journal | Diagnostic v3 tracking counts, scan metrics and ladders, separate timestamps and discrepancy detection. |
| Armory | Explicit profile level, recorded primary profession skills and profile-update time. |

Try the workflow with the synthetic fixtures before importing your own account:

```sh
forever-economy --db data/demo.sqlite ingest tests/fixtures
forever-economy --db data/demo.sqlite report
forever-economy --db data/demo.sqlite lots 100 --scope test-Horde
```

Report files contain personal character details. The database also archives the full private exports. Keep both under the ignored data directory. Each report manifest identifies exact source bytes by SHA-256. SQL tables retain original paths and normalization errors.

## Multiple captures and failures

Every distinct file is retained. Each import is one transaction. Failed decoding rolls back its observations and records the failure beside the original bytes. Other valid files in a batch can still succeed. A nonzero ingest exit status identifies an incomplete batch.

Market views select the largest embedded epoch for each dataset and scope. Ties use a deterministic hash ordering and appear in the status report. Accounting uses the union of observed event occurrences. Syndicator lacks a reliable capture time. After importing multiple distinct Syndicator exports, select one with `report --inventory-hash <full SHA-256>` or the corresponding account/inventory option. The manifest lists the available hashes.

## Verification

```sh
python -m pytest -q
python -m pytest -q -m private
ruff check src tests
ruff format --check src tests
mypy src
```

Public tests use six synthetic files in tests/fixtures. For the optional private regression, save a reviewed JSON report for a fixed export set at data/private-regression/expected-report.json. Keep the baseline independent of subsequent test runs. The test rebuilds a temporary database from data/inbox, compares the complete report, repeats the import, and checks database integrity. Set FOREVER_INBOX and FOREVER_BASELINE to use other private paths.

## Vendor opportunities

Copy config.example.toml to the ignored config.toml and set the Journal scope and Syndicator owner from your exports. Set your protected cash reserve, available budget and outstanding vendor exposure in integer copper.

```sh
forever-economy --config config.toml ingest
forever-economy --config config.toml opportunities --kind vendor
forever-economy --config config.toml opportunities --item 6217 --format json
```

Schema v3 also decodes the archived client item cache when upgrading an older database. The status report lists its build, item count and any decoding issue. If several caches or untimed inventory snapshots exist, select their full source hashes with --cache-hash and --inventory-hash.

The vendor command joins exact observed stacks with cached NPC payouts. It allocates whole lots within the selected character's cash after reserves and the remaining vendor exposure. Expired scans, missing payouts, ambiguous metadata and variant-sensitive gear receive explicit skip reasons. Use --as-of with an epoch in seconds for repeatable analysis of a saved market. Cash and payout snapshots are untimed and are identified separately. Before acting on a queue, verify the client build, character balance, variant, seller and listing in game.

See [DECISIONS.md](DECISIONS.md) for policy assumptions and [FORMAT_NOTES.md](FORMAT_NOTES.md) for the byte-level findings and remaining format questions.

## Exact stack offers

Schema v2 retains the stack size, whole-stack buyout in copper and represented listing count from Journal v3 tracking. The first ingest upgrades a v1 database transactionally using its archived bytes. For a capture with a Journal tracking dataset, pass its native scope from the status report:

```sh
forever-economy ingest data/inbox
forever-economy lots 6217 --scope "<Journal tracking scope>"
```

Add `--format json` for the snapshot epoch and full source hash. Only tracked signatures present in that capture appear. The Journal signature identifies the base item. Check the variant, seller and current availability in-game. Personal configuration belongs in the ignored config.toml or a *.local.toml file.

## AH resale scenarios

`forever-economy --config config.toml opportunities --kind flip` evaluates base items in a selected TSM profile and group (including subgroups). Configure the Journal, local TSM and regional TSM scopes explicitly. Set the deposit per lot, lost posting count, cash reserve, existing flip exposure and total speculative exposure. The example file contains synthetic settings. Review the actual deposit and commission in game.

The command compares whole lots with the cheapest price ladder and local recent, market and historical values. It models buying one stack of each selected item, keeps visible competition in the market, and excludes items already held on the account. Missing local evidence blocks a candidate. Regional sales data supplies context when available. A positive result is a conditional resale scenario. Use --as-of for a reproducible scan replay or --item and --format json to inspect a specific group's item.

## Learned recipes

Run ingest to upgrade a previous database to schema v4. The upgrade reconstructs recipe records from the original TSM bytes. Supply TSM's character spelling and native faction-realm scope.

```sh
forever-economy crafts --scope "Horde - Test" --crafter "First"
forever-economy crafts --scope "Horde - Test" --crafter "First" --format json
```

The report lists named learned recipes, complete reagent strings and counts, the output and its saved midpoint yield. Supply `--recipe-hash` when multiple TSM files exist. An empty list means the selected book contains no learned records for that character.

## Craft cost scenarios

Set the crafter, their Syndicator owner, the three native market/recipe scopes, budget, protected cash, shared experiment exposure and posting assumptions in the private `[craft]` section. Start with `crafts` to find a learned craft string. For example, with corresponding learned recipes in your own export:

```sh
forever-economy --config config.toml craft-cost c:2387 --via c:2963
forever-economy --config config.toml craft-cost c:2387 --batches 2 --format json
```

The first route buys missing materials. Each `--via` names an intermediate to make in the comparison route. A route shares intermediates and bag stock across all its steps. All bag materials are protected by default. Set per-item release limits under `[craft.surplus]` to allow use of unbound, unmodified trade goods in the crafter's own bags. A production estimate uses TSM's midpoint yield. Verify the range, skill, tools and conditions in the client before acting.

Missing materials are costed in whole observed packages. A cached Auctionator merchant price suggests a vendor to check. Add a timestamped `[craft.merchant."i:…"]` observation with the actual package price, size and stock to include that option. The example config shows the fields. An untimed cache entry alone lacks the information needed to price a whole purchase. Select `merchant_cache_hash` when several Auctionator exports exist.

JSON includes the material bill, exact lots, estimated sale proceeds, personal-use comparison where available, capital required, source hashes, timestamps and reasons a route is blocked. Use `--as-of` for a historical replay. Each route is an independent scenario for a single character.

## Holdings and manual mail

`holdings` shows cash, the NPC value of identifiable eligible bag stacks, and a conditional local-sale scenario. The cash-plus-bags interval covers priced units only. The JSON includes counts of omitted units by reason and holdings with missing AH evidence. A scenario can include protected personal materials when valuing the account. An actual disposition requires an explicit release.

```sh
forever-economy --config config.toml holdings --format json
forever-economy --config config.toml mail-queue
```

Configure the Syndicator realm, native market scopes, estimated postage per attachment and posting fees under `[holdings]`. Optional tables map each item to its recipient, per-owner surplus release limits and per-sender protected cash. The mail report identifies possible transfers to review before surplus is confirmed. It selects the fewest observed stacks needed for confirmed transfers, names slots in JSON, and deducts postage from each sender's remaining allowance. Verify travel and recipient needs before making a trip.

## Disenchant scenarios

`forever-economy --config config.toml disenchant 100 --format json` evaluates one observed single-piece lot. It reports the observed price and Enchanting skill even when verified Forever mechanics are missing. Use the enchanter's exact Armory scope. The buyer and enchanter can differ within the same realm and faction. In that case also set the enchanter's protected cash and the sender's postage.

To evaluate a distribution, supply a private `[de.items."i:<id>"]` table with `game = "Forever"`, a source reference, exact client build, item level, numeric item class and quality, and verified minimum skill. A nested `gear_quote` needs the source, observation epoch, Journal scope, confirmed unmodified base variant, single-piece buyout and net proceeds from selling that piece on the AH instead. The nested `outcomes` array describes mutually exclusive complete rolls, each with integer `probability_bps` and a `materials` table of output strings to counts. Include zero-output outcomes if applicable. Probabilities must total 10,000. The synthetic integration test demonstrates the complete format. No production loot probabilities ship with the app.

## Trading performance and active minutes

```sh
forever-economy performance --days 7
forever-economy performance --as-of 200000 --days 1 --basis fifo --format json
forever-economy log-time --start 180000 --minutes 5 --activity vendor
```

Start and end use Unix seconds. The performance window includes its start and excludes its end. Log a completed economic activity when the duration is known. A repeated identical entry is idempotent, overlapping activities are rejected, and adjacent sessions are allowed. Manually logged time remains in the local database. Without a time entry, the rate per active minute is unknown.

The performance view replays pre-window purchases for FIFO or LIFO matching and shows realized losses, matched units' mean holding time, open recorded purchase cost, turnover, and expenses by kind. A sale with unverified cost or settlement stays outside verified profit. The rate uses verified trade profit before postage and all logged economic minutes in the window. Coverage depends on which sessions the player records. The report lists postage separately and also shows its effect on verified profit.

## Daily manual queue

```sh
forever-economy --config config.toml daily --minutes 10
forever-economy --config config.toml daily --minutes 10 --as-of 180000 --format json --save
forever-economy daily-run
forever-economy daily-run <run-id> --format json
```

Run ingest first when upgrading to schema v6. Configure the sections for the workflows you use. Set estimated minutes including manual checking and travel under `[daily.minutes_per_action]`. The queue considers vendor trades, AH flips, one batch of each learned craft, verified disenchant scenarios, released holdings and mail. To limit craft analysis, set `daily.craft_targets` to a list of TSM craft strings. A `daily.craft_via` table maps each target to the intermediate recipe strings to compare. Set `daily.de_items` to inspect particular base items, including gear that still needs loot evidence.

For a craft purchase to enter the queue, the character's profession window must confirm the tool, skill and fixed yield used by the calculation. Under `[craft.readiness."c:<spell>"]`, record the selected TSM `recipe_hash`, named `crafter`, `observed_at` in epoch seconds, positive integer `fixed_yield`, `ready = true` and a short `source` reference. Confirm each intermediate too. The cost report remains available while facts are missing. Unsupported cooldowns and variable yields remain research scenarios.

JSON includes the evidence and reasons behind each strategy. Each run has a content-derived ID. `--save` archives the full result inside the local SQLite database. You can read it after adding newer captures or changing settings. Repeat saves of the same result reuse its ID.

Use `recipe-evidence --scope "Horde - Test" --crafter "First Test"` to reconcile a character's Journal learned-spell list with their TSM records. Add repeated `--spell` options to inspect specific spell IDs, including missing ones. Multiple untimed exports require explicit source hashes. The output identifies the evidence for a match and omits private identity keys. A spell seen only in the Journal can establish a positive observation while still lacking inputs and yield for costing.

Holdings also reports cash plus priced bag and bank assets, with coverage by storage location. Use its per-location unpriced counts when interpreting the account estimate. Stored items stay protected from disposition.

To compare a gear piece you already own, configure the exact material distribution and current intact-sale alternative under the existing DE policy, then release the item under the holder's `[holdings.release]` entry. Configure the holder's postage reserve and the enchanter's posting reserve. A base-item quote must match the unmodified, unbound item in a bag slot. Run `holdings --format json` to see the slot, foregone value, incremental expected return and downside. A qualifying cross-character route appears as a single mail-and-disenchant action in the daily queue. The slot is protected when ownership, skill, price, funding or loot evidence is incomplete.

Run ingest to upgrade existing databases to schema v7. The upgrade reads profession skills from the archived TSM bytes. Each craft-cost step reports the profession, observed skill and cap, and whether the export supplies a skill-up estimate. Use the recorded observation when deciding whether to spend materials for progression. Per-recipe skill-up chance requires additional Forever evidence.
