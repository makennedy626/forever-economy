# Supported export formats

Each accepted import retains its original bytes and SHA-256 in the local database. The public fixtures use synthetic players, times and inventory. Inspect a local capture with the status command for its dataset times, scopes and record counts.

## SavedVariables

The reader supports global assignments, keyed and positional tables, booleans, nil, integers, decimals, quoted strings and single-line comments. It consumes the complete file. Duplicate keys, unsupported escapes and trailing executable statements produce errors. Numeric escapes consume up to three decimal digits and must fit one byte. Strings remain bytes until a field requires text. Raw high bytes, NULs, quoted delimiters and escaped newlines occur in binary exports.

The file limit is 32 MiB. Literal parsing limits depth to 64 and the number of nodes to 1.5 million. CBOR decoding has separate depth, size and type checks. The byte archive preserves unknown fields for later inspection.

## Syndicator and Armory

Read Characters under SYNDICATOR_DATA version 2. SYNDICATOR_SUMMARIES contains overlapping observations. A character's details identify the name, realm and faction. Slot paths preserve owner and location. Use bankTabs when populated and fall back to legacy bank. Warband bank has a separate owner. Container metadata describes worn bags. Missing binding or cash values remain unknown. Auction expirations do not date the inventory snapshot.

Supported Armory HTML pages contain characterProfileInitialState in the character-profile-mount-initial-state script. Parse its literal JSON. Profile update times use milliseconds. Name and surname are separate fields. Profession tiers provide skill observations. Learned recipe ownership requires separate evidence.

## TradeSkillMaster

AppData wraps each payload in a LoadData envelope. Decode numeric market tokens in uppercase base 32. Parse numeric item IDs in decimal and retain quoted TSM variant strings. The ordered fields list names each metric. Preserve the market scope and downloadTime per dataset. APP_INFO.lastSync dates application synchronization. A dataset can have zero rows. The client cache section below documents the verified regional scaling. [TSM value-source definitions](https://support.tradeskillmaster.com/custom-strings/which-value-sources-can-i-use-and-what-do-they-mean)

In SavedVariables, realm-scoped internalData keys store CSV strings. Decode Lua escaping before applying CSV quoting. Buys and sales include stackSize, total quantity and per-unit price. Income and expense use type and amount. Expired and cancelled tables may contain only headers. Schema markers have separate keys. Both private counterparty fields and the multiplicity of identical rows matter for deduplication. See DECISIONS.md for cost-basis and transfer matching policy.

## Auctionator

The v8 price database contains realm tables with serialized=true and one-based byte-string chunks. Each chunk is a complete definite-length CBOR map. Reject trailing bytes and duplicate keys across chunks. The root may contain version and suffixes metadata alongside item and variant keys. An empty daily series can appear as an empty array.

Release 358 stores the last observed minimum in m, the largest daily minimum in h, lower daily minima in l and peak daily availability in a. The history reader falls back to h for missing daily lows. Scan days use the client's local midnight on January 1, 2020 as day zero. Preserve the native day keys. Browse and replicate times describe separate operations. The merchant cache records the price to buy stock from a merchant, so it cannot establish a vendor payout. [Publisher's release](https://www.curseforge.com/wow/addons/auctionator/files/9950251)

## Crafter's Journal

In v3 tracking, a signature identifies the item ID, stack size, whole-stack buyout and seller. Four base-1000 digits count listings by remaining-time bucket. The reference writer limits each bucket to 999 and filters near-minimum buyouts. Schema v2 groups equivalent signatures across sellers into exact observed lots. A scope's tracking time and scan time are recorded independently. [History.lua at v0.75.1](https://github.com/brunobasas/CraftersJournal/blob/e7a9a2074f8583683df470c54c56960cc5d65dd4/History.lua)

A scan ladder alternates rounded unit price and quantity. The writer may combine expensive levels into a weighted-average 40th level. Item quantity can include bid-only listings, while ladders require buyouts. Preserve and flag discrepancies. Recover stack size and total buyout from tracking signatures when available. A saved ladder alone cannot establish a purchasable stack. [Scanner.lua at v0.75.1](https://github.com/brunobasas/CraftersJournal/blob/e7a9a2074f8583683df470c54c56960cc5d65dd4/Scanner.lua)

## TSM client item cache

TradeSkillMaster v4.15.12 provides a reference for schema 20. ItemInfoSerializer.lua uses a flat CBOR array with fifteen fields per row. Its encoder compresses the bytes and applies base64. Static inspection and bounded decoding of a Forever export confirmed raw DEFLATE, a definite-length array, byte-string identifiers and names, and integer metadata. A negative-one sentinel means unknown. This implementation handles the string layout for game version 1.60.x. An unsupported cache records a diagnostic beside its source and leaves the independent accounting CSVs usable. The archived bytes retain unknown layouts.

The item cache version string contains the cache schema, locale, game version and build number. The sixth field of a row is vendorSell, obtained from the client's item information API. Its units are copper per item. Cached item strings retain variants. The build identifies the observed client; the data has no capture timestamp. Source hashes distinguish exports of the same build. A local comparison of a base-item cache row against its recorded vendor receipts gave the same per-unit payout.

AuctionDBConfig.lua in the same release divides the regional sale-rate and daily-volume integers by 1,000. For example, a synthetic stored rate of 125 represents a regional fraction of 0.125, and a stored daily volume of 2500 represents 2.5 units/day. Preserve the raw integers for comparisons. [Publisher's reference release, All Rights Reserved](https://www.curseforge.com/wow/addons/tradeskill-master/files/10038686)

## Learned crafts and disenchant evidence

Schema v4 reads the native TSM faction-realm key matching `f@<scope>@internalData@crafts`. Each craft string maps to a name, profession, output item string, positive numResult, hasCD flag, counts keyed by reagent string, and characters under players. A player value can be true or a table of quality details. Preserve complete item and craft strings. ProfessionScanner.lua obtains the client quantity range and stores the floor of its midpoint. It saves consumed reagent quantities and a cooldown flag. The export loses the range endpoints and the flag gives no ready time. CraftInfoDB.lua records players at scan time and removes inactive owners during cleanup. [TSM v4.15.12 release archive](https://www.curseforge.com/wow/addons/tradeskill-master/files/10038686)

Journal Collection.lua records positive learned spell observations under character keys. Keys.lua also merges legacy keys. A profession overlap or shared name prefix cannot establish that a GUID-scoped collection belongs to a named TSM crafter. Journal's disenchant module describes its loot table as Classic data with uncertain applicability to Forever. The supplied exports establish no Forever probability distribution. [Collection.lua](https://github.com/brunobasas/CraftersJournal/blob/e7a9a2074f8583683df470c54c56960cc5d65dd4/Collection.lua) · [Keys.lua](https://github.com/brunobasas/CraftersJournal/blob/e7a9a2074f8583683df470c54c56960cc5d65dd4/Keys.lua) · [Disenchant.lua](https://github.com/brunobasas/CraftersJournal/blob/e7a9a2074f8583683df470c54c56960cc5d65dd4/Disenchant.lua)

Auctionator's AUCTIONATOR_VENDOR_PRICE_CACHE can contain both integer and fractional unit prices keyed by a decimal base item string. The reference writer divides the merchant's package price by its stack count for unlimited-stock entries. Its saved mapping omits package size, timestamp and merchant. Display these entries as unit-price hints. Record a current whole-package observation to include the merchant in a shopping calculation. [Auctionator source](https://github.com/Auctionator/Auctionator/blob/master/Source/CraftingInfo/Main.lua)

TSM's global internalData destroyingHistory key can be an empty table. Destroying settings and target characters establish neither the applicable skill threshold nor a probability distribution. The disenchant command accepts independently supplied private Forever observations and reports a blocker when they are absent.

In TSM 4.15.12, LibTSMService/Source/Ledger/Mail.lua obtains the winning bid, consignment and quantity from the collected auction invoice. RecordMail rounds (bid minus consignment) divided by quantity to the nearest copper, with halves rounded up. The sale price excludes the returned deposit. Transactions.InsertAuctionSale writes the source as Auction. The purchase path also rounds its per-unit price. Multiplying the exported price by units reconstructs the recorded ledger value. The original invoice total can differ because the export has lost sub-copper unit precision. [TSM 4.15.12 source release](https://www.curseforge.com/wow/addons/tradeskill-master/files/10038686)

Journal Collection.lua stores each profession's known spells as a dense one-based array of numeric spell IDs. Keys.lua can merge legacy name-based collections. In the supported exports a character-scoped TSM playerProfessions record may contain a trade hyperlink with a realm number and hexadecimal player identifier. The Armory character.avatar.url path encodes a realm number and decimal character identifier. Compare those numeric components locally. Require a unique named TSM trade-link identity for this scope and reject a conflicting Armory match or multiple matching Journal keys. Neither name prefixes nor a similar profession list identify a Journal collection. The recipe-evidence view reads the original hashed archives on demand and emits no GUIDs. [Journal collection writer](https://github.com/brunobasas/CraftersJournal/blob/e7a9a2074f8583683df470c54c56960cc5d65dd4/Collection.lua)

### Profession skill and Armory profile validation

TSM v4.15.12 records profession skill in a character-scoped `s@<name> - <faction> - <realm>@internalData@playerProfessions` table. Each profession's `level` and `maxLevel` are the last observed skill and cap. The writer in `LibTSMService/Source/Profession/Internal/PlayerProfessions.lua` copies these through `UpdatePlayerProfessionInfo`. A station can produce a zero/zero entry. Missing ranks, nonpositive caps and ranks above the cap leave progression unknown. The table lacks an observation timestamp and a per-recipe skill-up chance. Reproduce the join by selecting the same TSM hash, native scope and named crafter in `crafts --format json`.

The inspected Armory pages contain one UTF-8 JSON assignment in the named character-profile script. The reader limits its payload to 1 MiB, nesting to 64 levels, and the decoded tree to 50,000 values. It rejects duplicate object keys, nonfinite numbers, multiple matching assignments and trailing script content. Original HTML stays in the import archive.

### Public Forever inputs

The optional companion requests the en-US Forever US Armory character page using the two-part lowercase slug from a scoped Syndicator name. The raw HTTPS response contains the same initial-state JSON as a saved browser page. The markup outside that object can differ. Require matching name, slug, US region, Normal ruleset and Horde faction. A page marked outdated or an HTTP error supplies no new observation.

Both public CSVs use a single UTC `updatedAt` per file, decimal base item IDs and integer copper prices. Names can be empty or quoted. Realm columns after name are marketValue, minBuyout, recent and historical. Regional columns are marketValue, historical, avgSalePrice, saleRate and soldPerDay. Convert the last two regional decimal fields to integer thousandths with no rounding. Reject mixed timestamps, noncanonical headers, nonintegral copper, excess fractional precision, repeated IDs and malformed rows. The reader limits each file to 16 MiB and 250,000 data lines. A zero recent value supplies no usable positive anchor.

[Pricing data from TradeSkillMaster](https://tradeskillmaster.com). [Public feed specification](https://tradeskillmaster.com/public-data), [Forever US Normal-Horde items](https://public-data.tradeskillmaster.com/forever/us/realm/normal-horde/items.csv), [Forever US regional items](https://public-data.tradeskillmaster.com/forever/us/region/items.csv).
