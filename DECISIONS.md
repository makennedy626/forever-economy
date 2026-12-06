# Engineering decisions

## 1. One local account per database

Use Python 3.12 and SQLite with strict tables, foreign keys and a versioned initial migration. The CLI is the entry point. Runtime parsing and reporting use the standard library. Windows requires the IANA time-zone database supplied by tzdata. Schema, parser and accounting policy start at version 1. Rebuild a separate database from the archived inputs when comparing parser versions.

## 2. Content-addressed inputs and atomic observations

Check file identity, length and timestamps before and after a bounded read. Hash the original bytes. Archive those bytes, original path, status, parser version and error in SQLite. This keeps unknown fields and invalid payloads available for future decoding. Normalized evidence points back through snapshot IDs to the original file hash. A writer obtains a SQLite write lock before checking for a duplicate. Per-file savepoints allow a failed import to retain its diagnostics without retaining partial observations. Reports read one consistent database transaction.

## 3. Source-specific time and identity

Use embedded epochs per dataset and scope. Display America/Chicago time. An identical epoch in several exports uses the lexicographically smallest hash as a reproducible presentation tie-breaker. Ties remain visible. A hash tie-breaker conveys no information about collection order. Absence of Syndicator capture time requires explicit selection when several exports exist. Accounting event times order events. Armory profile-update times apply only to the reported profile.

Preserve native realm, faction and region labels. A single database is explicitly scoped to a player account. Armory's ruleset identity and the source realm names remain separate. Price observations retain the complete TSM item string. Inventory retains the full linked item payload, which may include viewer-dependent fields. An inventory link and a TSM variant require a verified translation before valuation.

## 4. Inventory ownership

Identify occupied slots by source snapshot, owner, location and path. Prefer each character's populated bankTabs view, with legacy bank as a fallback. Tabbed and legacy views of a bank can overlap. Keep the original bytes of both. Warband bank uses its own owner and location. Container definitions describe worn bags. Equipped items and outstanding auctions remain separately visible. This milestone calculates character cash only. Guild holdings, pending mail money and historical inventory liquidation value have no contribution to that cash total.

## 5. Ledger policy v1

The fingerprint includes realm, CSV kind and all required decoded fields. Retain an occurrence ordinal for identical rows inside each CSV. Across overlapping snapshots the ledger uses the maximum observed multiplicity per fingerprint. This assumes cumulative exports. Disjoint exports containing identical trades at the same recorded second cannot be distinguished from overlapping copies without an external transaction ID.

Treat recorded price as per unit and quantity as total units. Stack size must divide quantity in the supported CSV format. Allocate observed purchase lots FIFO within the TSM scope and full item string. Purchases across characters in the same scope share a basis pool. At equal timestamps process sales before purchases to avoid using a potentially later acquisition. Stable fingerprint and occurrence order break remaining ties. Report missing acquisition units and refrain from assigning profit to a partly matched sale. Vendor proceeds carry no auction commission. The supported TSM writer deducts the actual auction house cut before saving the rounded unit price. Calculate matched auction margins on those recorded unit prices. Failed-post deposits remain separate expenses when observed.

The FIFO result describes the exported trades. Older starting inventory can have a different acquisition cost. Use integer copper and Decimal for ROI rounded to two decimal places, half-even. Complete matched expense and income transfer legs require reversed parties, the same realm and amount, and a time difference of at most five minutes. The window is an explicit matching policy. Both recording characters provide evidence of account membership. Report unmatched legs separately. Postage has its own expense line.

## 6. Limits of the current decision

Market observations diagnose saved state. Auctionator history and Journal ladders lack a guaranteed current purchasable lot. Source prices, vendor purchase prices, realized vendor receipts and verified NPC sell values are separate concepts. A record of a past sale is evidence for that sale. No ranking, material allocation or spending engine ships in this milestone. Zero issued trades reserve zero cash and materials. Allocation, cooldown, DE and craft tests belong with those later engines. Verified metadata, per-lot prices, fresh scans and an explicit budget policy are prerequisites for the next vertical slice.

## 7. Vendor planning policy v1

Use the build-stamped NPC payout and the complete Journal stack buyout. For a stack of N units, the permitted buyout is the smaller of the percentage-of-proceeds ceiling (rounded down to copper) and the gross proceeds less N times the minimum unit profit. Require positive profit. Vendor sales incur zero AH commission. A regional demand estimate has no role in a guaranteed NPC payout.

The spend limit is the minimum of requested budget, character cash after reserve, and the vendor exposure cap after existing exposure. A negative limit becomes zero. Sort eligible lot groups by attainable absolute profit at the initial budget, then by exact ROI, item and lot details. Allocate once from the declining balance. This greedy order prioritizes profitable groups and does not promise the global optimum. Observed seller identity may be unavailable. The live check includes ownership of the listing.

The base-item queue currently covers consumables, reagents, trade goods and recipes. Other classes require exact-variant evidence before allocation.

A 15-minute default freshness window is a configurable planning assumption. Historical replay selects the latest tracking snapshot at or before the supplied decision epoch. Equal-time competing snapshots block planning. Build and inventory captures have no reliable epoch and are identified by hash. A plan from an old scan is a replay and requires fresh evidence before execution.

## 8. Resale policy v1

Compare one whole stack against the local minimum of recent, market and historical prices. Require an exact-lot record and a reconciled ladder from the same Journal capture. Remove only that stack from its rounded price rung. Cap the resale target at the lower of the three local anchors and the next competing unit price less one copper. Reject scenarios that would clear the market. A remaining competing stack at the original price constrains the target.

Round the modeled commission up to copper. Charge configured forfeited deposits as costs and reserve the final posting deposit as tied-up cash. Net ROI uses acquisition cost plus forfeited deposits as its denominator. The model uses explicit scenario assumptions for deposits, exposure and commission. Unknown local demand keeps a result conditional. Limit each item to one lot and skip existing holdings until their allocation is resolved. Spend from the tightest applicable account, category, per-item and speculative limits. Each invocation models an independent scenario; combining queues requires shared allocation.

## Recipe ownership and yield

Use the character entries on a faction-realm's TSM recipe record as positive evidence of learning a recipe. Select one TSM capture explicitly when several have been imported because learned ownership lacks a reliable capture timestamp. An absent record leaves learning status unknown. Keep each recipe book atomic so an unsupported recipe invalidates that book while accounting remains available. The archived source and saved diagnostic identify the affected field. Keep the observed midpoint yield separate from guaranteed output, skill-ups, tool availability and cooldown readiness.

## Craft scenarios

The caller chooses the target, batch count and intermediate recipes. Pool all demand for an intermediate before applying ceiling division by the saved midpoint yield. Reject cycles, unresolved cooldowns and missing learned records. A branch may consume only explicitly released units from the selected character's unbound base-material bag stock. Quoted surplus and intermediate leftovers receive zero credit. The bounded whole-lot search minimizes total cash, breaking ties by units purchased. Its demand limit is 1,000 units per reagent and it rejects more than one million state visits per purchase calculation.

Charge consumed owned materials at the greater of their recorded NPC proceeds and their conditional net local sale proceeds. Require evidence for both alternatives. For the crafted output, take the lowest of local recent, market and historical unit values and one copper below the observed cheapest competing listing. Round commission upward for each planned posting, assuming full stacks followed by one partial stack. Deduct lost deposits. ROI divides projected profit by material outlay, foregone owned proceeds and lost deposits. The final returned deposits also consume capital. The personal-use comparison values the observed whole-stack cost to buy the same estimated output and charges no AH sale costs to the user. Skill-ups and time savings remain unpriced.

## Valuation and material routing

Inventory valuation uses one selected inventory and item-cache capture, the configured realm/faction, unbound bags and supported base item classes. Identifiable display-level and specialization fields may appear in an otherwise neutral hyperlink. Modified, ambiguous and equipped items stay outside the estimate. The low scenario adds eligible NPC payouts to recorded cash. The higher scenario selects the better of the NPC payout or modeled AH net for each owner and item. Missing AH observations contribute only the known NPC alternative. This partial liquidation range excludes bank, mail and outstanding auctions. It measures neither realized profit nor all account assets.

Keep every quantity protected unless the player explicitly releases units. A configured recipient keeps that item for progression. Mail only between observed characters in the same realm and faction, after reserving the sender's cash, with postage charged for each selected source stack. An unconfirmed release is a review item. Economic comparisons for sales cover the released quantity alone. Disenchanting an item requires separate verified eligibility and distributions.

## Disenchant risk

Evaluate one confirmed unmodified piece at the observed single-piece buyout. Require an independently sourced Forever distribution for that exact build, item, quality, class and item level. Validate the enchanter's named skill observation and eligibility. Value each complete outcome at conservative net material sale proceeds, charging modeled commission and lost deposits. Use exact rational probabilities for the mean, variance, expected ROI and probability of a loss. Subtract purchase and postage once. Expected ROI divides expected profit by acquisition cost, postage and expected forfeited deposits. Budget for the most expensive outcome's posting capital. Compare expected proceeds after postage with the direct NPC and conditional AH alternatives. All positive results remain conditional on the supplied evidence, liquidity and in-game verification.

## Performance periods and manual time

Use a half-open UTC interval and archive the ledger events before its start when matching costs. FIFO remains the default. LIFO is an explicit alternative in performance analysis. Windowed loss totals include negative trades with fully known basis and settlement. Mean days to sale weights each matched unit's holding time equally. Turnover divides the matched purchase cost of sold units by the time-weighted average observed open purchase cost within the window. Open purchase basis ignores unobserved crafting, consumption and other disposals. It describes an accounting pool separate from observed bag contents. At the same recorded second a sale precedes a purchase, avoiding an unsupported attribution. Return exact rational strings for fractional ratios and null for an unknown denominator.

Use manually recorded non-overlapping activity intervals. Count their intersection with the report period. Internal transfers stay outside expenses. Profit per active minute uses known trade margins and only recorded time. Postage and other operating expenses stay separately visible. Schema v5 adds the local interval table without altering historical imports.

## Daily queue policy 1

Collect individually eligible auction lots before assigning the budget. Order projected trade profit per estimated active minute, then absolute projected profit and stable action identifiers. Reserve each character's cash net of their strongest configured reserve, each category's budget and each purchasable lot. Keep AH flips to one lot per item. A resale scenario needs its original competing supply, so it cannot share purchases of the same item with another action. Spend projected proceeds only after the player confirms an actual sale in a new capture.

The speculative pool spans flips, crafts and disenchanting. Crafts and disenchanting also share the experiment pool. Use the smallest configured limit and the largest declaration of existing exposure for each shared pool. The enchanter funds output posting costs when another character buys the input. Each route uses eligible bag units once within the largest explicit release and within its own activity's allowance. Cash from liquidating existing holdings is distinct from profit with a known acquisition cost. These dispositions and mailing follow qualified margin opportunities. The queue is a deterministic greedy schedule. Travel and manual work times are editable estimates. The local run archive stores the assumptions, selected evidence, allocation and decision time together.

A reconciled Journal collection adds positive historical spell observations to the named recipe evidence view. Each queried spell carries its own TSM and Journal evidence. An absent or unassigned spell has unknown ownership. Only the TSM recipe with named ownership supplies costable inputs and output in the current planner. The source archive retains unmatched collections and historical profession details.

## Stored assets and held disenchanting

Account valuation adds identifiable unbound assets in character banks to the bag appraisal. Shared bank assets use the configured market only when all characters in the chosen capture share its realm and faction. Report observed and priced units separately by location. Mail, outstanding auctions and equipment contribute unknown value. The interval gives modeled proceeds on the priced subset. Unpriced units prevent a full-account upper bound. Only released bag contents enter the action queue.

For one released, unmodified gear piece, use the better of the NPC payout and a current, exact-piece net AH quote as the opportunity cost of destruction. Take that amount out of each outcome when measuring incremental profit and downside. Include foregone value in the piece, experiment and speculative exposure limits. Cash requirements include only postage and posting capital. Reserve postage on the holder and deposits on the enchanter. Direct mail of held gear requires a qualifying disenchant result. Reserve the slot once in the daily allocation and include the time for both mailing and disenchanting.

Price competition after a proposed resale purchase is measured in units up to the target plus 10%, with a minimum one-copper band. By default exclude more than ten proposed stacks of competing units within that band. Treat the compressed final rung of a full ladder conservatively when its underlying prices could fall inside the band. Both `flip.competition_band_bps` and `flip.max_competing_stacks` are editable decision thresholds. Regional sell-through cannot establish local demand.

### Craft skill progression

Schema v7 indexes the TSM character's observed skill and cap from each archived export. Every costed step reports room under the observed cap. A skill of 14/15 leaves room for one point in that saved state. The chance of gaining that point on the next craft remains unknown. Skill progression carries no copper value in profit, personal-use savings, or daily ranking.

Armory parser revision 2 rechecks archived profiles on upgrade. A failed check preserves the original bytes and prior normalized observation under “Unverified legacy profile” and excludes it from identity and Enchanting joins. A profession used to assess eligibility must match the selected local ruleset and faction. Journal and Syndicator use distinct native realm labels, so their mapping remains explicit in configuration.

### Public refresh companion

The user requested automatic public collection. Only the separate forever-sync entry point initiates network requests. Each run uses fixed HTTPS endpoints, anonymous requests, response limits and conditional validators. Schema v8 keeps a local URL, source hash, last successful check and HTTP validators. Serialize each provider check and cache update in a single write transaction. A failed response leaves the previous accepted capture intact. An identical character object at the same profile epoch reuses the earlier observation even if website markup changed.

Store public TSM captures under distinct dataset names. For each metric group, choose the newest eligible observation by embedded time, preferring native AppData on equal timestamps for its additional variant and quantity coverage. Same-provider ambiguity still blocks selection. Public prices cannot supply a purchasable lot, validate a variant or refresh the local Journal scan. Store scan time separately from cache validation time. Cached data can exceed a decision policy’s maximum age.
