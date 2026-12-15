---
module: candidates
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Кандидати — data

The statements are in `src/trading_agent/state/schema.py` (`CANDIDATES_V1` … `CANDIDATES_V4`), the
reads and writes in `state/candidate_store.py`. Migrations go forward only.

## `data/candidates.db`, version 4

Written only by the selection, which migrates it at every start (`make migrate DB=candidates` at a
deploy). The cycle reads it read-only from version 3, its report columns empty (`unreadable_reason`).

| Table | A row is | Key columns |
|---|---|---|
| `selections` | one attempt at a month's selection | `id`; `month` (`YYYY-MM`); `status` `RUNNING`/`OK`/`FAILED`; `reason`; the funnel `universe`, `healthy`, `priced`, `reasonable`, `shown`; `median_pe`, `median_pfcf`; `method`, the thresholds T1–T8 as JSON |
| `selection_failures` | how many companies one check failed, and how many it could not judge | (`selection_id`, `check_name`): `roc` … `warning:going_concern`, `market_value`, `trading`, `unchecked` |
| `companies` | a company of a selection's universe | (`selection_id`, `cik`); `ticker`, `name`, `exchange`, `sic` (NULL: the SEC gives none) |
| `candidates` | a row shown, rank 1 the cheapest | (`selection_id`, `rank`), unique `cik`; `price`, `price_session`, `price_source` `BROKER`/`TIINGO`; `market_value`, `pe`, `pfcf`, `roc`, `margin`, `margin_avg5`, `net_debt_to_ebitda`, `fcf_years`, `revenue_growth5`; `tenk_url`, `newest_filed`; `figures` JSON; `dividend` `YES`/`NO`/`UNKNOWN`, `dividend_yield`, `dividend_mark` `ONE_OFF`/`CUT`; `revenue_growth1`, `revenue_cagr3`, `growth_label`, and each growth figure's `_why` |
| `findings` | a line on the Findings tab | `id`; `selection_id`, `cik`, `kind` `WARNING`/`NOTE`/`REPORT`, `what`, `filing_url`, `filed`, `found_at`, `quote`; unique (`selection_id`, `cik`, `kind`, `filing_url`, `what`) |
| `report_conclusions` | one company's conclusion for one quarter, across selections | (`cik`, `period_end`); `ticker`, `quarter` (`Q3 FY2026`), `form`, `accession`, `report_url`, `filed`, `announced` and `announced_from` (`8-K`/`ALPHA_VANTAGE`); `days`, `days_before`; revenue and operating income and their year-before values; `revenue_state`, `margin_state`, `eps_state`; `eps_reported`, `eps_estimate`, `eps_read_at`; `*_pending_since`, `*_misses`; `improved` 0–3; `figures` JSON; `news`; `change`; `shown_at` (indexed) |
| `estimates` | what Alpha Vantage gave for a ticker's quarter | (`ticker`, `fiscal_end`); `reported_on`, `eps_reported`, `eps_estimate`, `read_at` |
| `estimate_requests` | one request to Alpha Vantage | `id`; `ticker`, `asked_at` (indexed), `outcome` `ANSWERED`/`NO_QUARTERS`/`REFUSED`/`LIMIT`/`FAILED` |

`schema_version` is the migration runner's. Times are UTC ISO-8601; dates ISO. A figure in `figures`
carries its `name`, `value`, `period_end`, `accession`, `form` and `filed`; the two Alpha Vantage
figures carry the source's name and `read_at` in place of a filing.

**Rules the store keeps that the schema cannot:**

- A selection leaves `RUNNING` once: `OK` with its funnel, failures, companies, candidates and
  conclusions in one transaction, or `FAILED` with its reason, its funnel as far as it got, its
  failures, and no company or candidate.
- An `OK` funnel has every count, none larger than the stage before; `universe` counts its
  `companies`, `shown` its `candidates`, ranked 1 to N.
- A candidate is one of its selection's companies, has a P/E or a P/FCF and at least one figure;
  `newest_filed` is the newest of its figures' filing dates. Its dividend and growth columns are
  all set or all NULL (a selection made before them); a growth figure or its `_why`, never both.
- A finding is about a candidate of an `OK` selection, stored once. A `NOTE` carries its quote.
- A conclusion's `change` and `shown_at` move together, when it is first stored or a fact changes
  state; the store names the change (`NEW`, `FIGURES_CAME`, `ESTIMATE_CAME`, `AMENDED`, `SETTLED`)
  from what moved, and refuses a fact that moves with no new report and nothing pending. `news` is
  kept as first decided, unless an amendment decides it again.
- A newer answer updates a kept estimate, but a figure it leaves out stays.
- Nothing is deleted: selections, conclusions, estimates and requests are all kept.

## `earnings_calendar` in `data/disclosures.db`

The expected report dates as last read, one row per (`symbol`, `report_date`): `time_of_day`
(`pre-market`, `post-market` or NULL, checked in code), `fiscal_date_ending`, `read_on` (the New
York date). Replaced whole, in one transaction, by each good read of the collection's `earnings`
step (`DisclosureStore.replace_earnings_calendar`); a failed read keeps the calendar before. The
cycle reads it for the Calendar tab, the Positions tab's Earnings column and 📅 messages.
`symbol` is the source's spelling (`BRK.B`).

## The portfolio rules in `data/state.db`

`rules_in_force` and `rules_events` hold the owner's two rules and their changes. The cycle writes
them with `candidates.rules`' decisions; they are described in
[Таблиця й сповіщення — data](../dashboard/data-model.md).

## Files

`data/tmp/companyfacts.zip` and `submissions.zip`, about 1.4 and 1.6 GB, at most 4 GiB each, exist
only while a selection runs: deleted at its end, whatever happened, and at the start of every run.
