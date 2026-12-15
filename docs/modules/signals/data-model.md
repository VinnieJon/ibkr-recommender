---
module: signals
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Insider signals — data

`disclosures.db`, schema version 3 (`DISCLOSURES_SCHEMA_VERSION` in `state/schema.py`), a chain of its own run by
`state/migrations.apply_disclosures_migrations` — forward only, each version in one transaction. The collection,
`make set-line` and `make migrate DB=disclosures` migrate it. The monthly selection writes `price_symbol_months`
alone; everyone else only reads ([contracts.md](contracts.md)). A company is its ten-digit CIK, never its ticker.
The SQL of versions 1 and 3, statement for statement, is in
[features/iter4-insider-signals/data-model.md](features/iter4-insider-signals/data-model.md), held to the code by
`tests/test_disclosures_schema.py`.

## Facts — what the sources said, independent of the method

| Table | A row is | Key and columns |
|---|---|---|
| `collections` | one daily pass | `id`; `started_at`, `finished_at`, `status` `RUNNING`/`OK`/`FAILED`, `alive_at` |
| `checks` | one try at a source | `collection_id`, `source`; `outcome`, `reason`, `new_items`, `covered_through` |
| `bulk_quarters` | a quarterly data set loaded | `quarter` (`2013Q1`); `loaded_at`, `trade_rows` |
| `issuers` | a company, as the latest ticker map has it | `cik`; `ticker` (NULL: vanished), `exchange`, `map_date` |
| `insiders` | a director or officer | `cik`; `name`. A 10% owner who is neither is never stored |
| `filings` | a Form 4 or 4/A | `accession`; `issuer_cik`, `form_type`, `filed_date`, `accepted_at`, `first_seen_at` |
| `purchases` | one line coded P, kept even if excluded | `id`, (`accession`, `line_no`); `owner_cik`, `price` |
| `trade_months` | a month an insider traded in the open market | (`owner_cik`, `year`, `month`) — all labels need |
| `daily_bars` | one instrument's session from one source | (`instrument`, `session`, `source`); `raw_*`, `adj_*` |
| `shares_outstanding` | one reported share count | (`issuer_cik`, `as_of`, `filed_date`); `shares`, `basis` |
| `price_symbol_months` | a symbol asked of the free source in a month | (`month`, `symbol`); `first_requested_at` |
| `earnings_calendar` | one expected earnings report | [Candidates](../candidates/data-model.md) describes it |

- `checks.covered_through` is the source's cursor. `checks.source` is checked in code — `sec`, `broker`, `prices`,
  `earnings`; older rows also say `house`, `senate`.
- `purchases.held_in_paper` is the "held in the account" mark at first record, NULL when the broker was not read;
  the column kept its name when the account became the live one.
- `daily_bars.instrument` is a CIK or an index fund, `SPY` or `IWM`. The broker gives no prices as traded: its rows
  hold split-restated `split_*` and leave `raw_*` NULL; the free source's hold `raw_*`. Both hold `adj_*`.
- `price_symbol_months` is shared: the monthly selection's asks of the free source count here too.

## Derived — keyed by method version

| Table | A row is | Key and columns |
|---|---|---|
| `insider_labels` | an insider's label for one year | (`owner_cik`, `year`, `method_version`); `label` |
| `purchase_exclusions` | why a purchase is left out | (`purchase_id`, `method_version`); `reason`, `decided_at` |
| `signals` | one company, entry session and label | `id`, (`method_version`, `issuer_cik`, `entry_session`, `label`) |
| `signal_purchases` | a purchase in a signal | (`signal_id`, `purchase_id`) |

A signal carries its first price, `size_class`, entry and exit prices for the stock and the index, `early_exit`,
and either `outcome` — the stock's change less the index's, a fraction — or `excluded_reason`; open while it has
neither. Only version 1's rows exist: version 2 reads them (`SIGNALS_OF`).

## Decisions — only ever added

| Table | A row is | Key and columns |
|---|---|---|
| `lines` | one pass/fail line | `id`; `threshold` (0.0025 is +0.25% over 30 days), `recorded_at`, `recorded_by` |
| `verdicts` | one verdict of a snapshot | `id`; `formed_at`, `method_version`, `line_id`, `scope`, `verdict` |
| `verdict_stats` | one label and size class of a verdict | (`verdict_id`, `label`, `size_class`); `mean`, `margin` |
| `verdict_exclusions` | purchases counted under one reason | (`verdict_id`, `reason`); `purchases` |
| `verdict_leads` | the lead in one size class, method v2 | (`verdict_id`, `size_class`); `months`, `mean`, `margin` |

`verdicts.verdict` is NULL exactly when `line_id` is: `WORKS`, `DOES_NOT_WORK`, `CANNOT_TELL`, and
`MEASUREMENT_SUSPECT` in version 1's rows only.

## Retired

`congressional_reports` and `congressional_trades` hold the House's reports collected until 24 October 2026. Nothing
writes or reads them ([ADR 0019](../../adr/0019-retire-congressional-trades.md)).

## Rules the store keeps that a schema cannot

- **R-1 — one fetch per outcome.** A stock's entry and exit come from one fetch, and its index's from one.
- **R-2 — prices as traded for the day-range check and market value.** A broker row with `raw_*` is refused.
- **R-3 — no average before a line.** `verdict_stats.mean` and `verdict_leads.mean` stay NULL without one.
- **R-4 — append only.** Lines and verdicts are never changed; facts are upserted by their source keys; derived
  rows are replaced only within their own method version.

Partial indexes serve two hot reads: filings still without an acceptance time, and open signals.
