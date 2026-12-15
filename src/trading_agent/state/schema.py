"""SQLite schema definitions (raw SQL lives only in the ``state`` package).

Four files, each with its own versions (ADR 0013): ``state.db`` (``SCHEMA_V*``),
``disclosures.db`` (``DISCLOSURES_V*``), from Iter 5 ``candidates.db`` (``CANDIDATES_V*``) and, from
Iter 7, ``notifications.db`` (``NOTIFICATIONS_V*``, ADR 0022).
Statements in a version are ordered so that foreign-key targets are created before the tables that
reference them. Each entry is exactly one statement: the runner executes them one by one inside a
single transaction per version.
"""

from __future__ import annotations

CURRENT_SCHEMA_VERSION = 9

SCHEMA_V1: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS schema_version (
        version    INTEGER PRIMARY KEY,
        applied_at TEXT NOT NULL          -- ISO8601 UTC
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS runs (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        started_at      TEXT NOT NULL,
        finished_at     TEXT,
        status          TEXT NOT NULL,    -- RUNNING | OK | FAILED
        error_message   TEXT,
        components_json TEXT
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS positions_history (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        captured_at    TEXT NOT NULL,
        account_id     TEXT NOT NULL,
        symbol         TEXT NOT NULL,
        quantity       REAL NOT NULL,
        avg_cost       REAL NOT NULL,
        last_price     REAL,
        unrealized_pnl REAL,
        raw_json       TEXT
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_pos_hist_symbol_time
        ON positions_history(symbol, captured_at);
    """,
    """
    CREATE TABLE IF NOT EXISTS hwm (
        account_id         TEXT NOT NULL,
        symbol             TEXT NOT NULL,
        hwm_price          REAL NOT NULL,
        hwm_set_at         TEXT NOT NULL,
        position_opened_at TEXT,
        PRIMARY KEY (account_id, symbol)
    );
    """,
    # Dropped again by version 4, with its two indexes. Left here because a shipped version is
    # never edited (ADR 0004): every file up to version 3 was created by exactly these statements.
    """
    CREATE TABLE IF NOT EXISTS ct_signals (
        signal_id     TEXT PRIMARY KEY,
        politician    TEXT NOT NULL,
        chamber       TEXT,
        symbol        TEXT NOT NULL,
        side          TEXT NOT NULL,      -- BUY | SELL
        size_bucket   TEXT,
        trade_date    TEXT NOT NULL,
        filed_date    TEXT,
        first_seen_at TEXT NOT NULL,
        raw_json      TEXT
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_ct_symbol ON ct_signals(symbol);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_ct_trade_date ON ct_signals(trade_date);
    """,
    """
    CREATE TABLE IF NOT EXISTS recommendations (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        issued_at    TEXT NOT NULL,
        rec_type     TEXT NOT NULL,       -- TRAILING_STOP | CT_SIGNAL
        symbol       TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        run_id       INTEGER,
        FOREIGN KEY (run_id) REFERENCES runs(id)
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_rec_symbol_time
        ON recommendations(symbol, issued_at);
    """,
)

# Iter 3. Contract: docs/modules/broker/features/iter3-ibkr-connector/contracts/state-schema-v2.md.
# Forward only (ADR 0004): ADD COLUMN cannot be repeated or undone, so nothing here may be wrong.
SCHEMA_V2: tuple[str, ...] = (
    # AC-03 judges a new price against the last one accepted, not against the peak: the peak stays
    # at the high while the last accepted price follows the market down. NULL on rows from Iter 1.
    # An accepted price is positive (AC-03 refuses the rest), and a price never comes without its
    # time. Both CHECKs now, because adding one later means rebuilding the table.
    """
    ALTER TABLE hwm ADD COLUMN last_accepted_price REAL
        CHECK (last_accepted_price IS NULL OR last_accepted_price > 0);
    """,
    """
    ALTER TABLE hwm ADD COLUMN last_accepted_at TEXT
        CHECK ((last_accepted_at IS NULL) = (last_accepted_price IS NULL));
    """,
    # How the stored peak came to be (AC-07, ADR 0007). Every peak written before this version was
    # an observed price, which is what the default says.
    """
    ALTER TABLE hwm ADD COLUMN hwm_origin TEXT NOT NULL DEFAULT 'OBSERVED'
        CHECK (hwm_origin IN ('OBSERVED', 'REPAIRED'));
    """,
    # ADR 0007: a repair is the only write that may lower a peak, so it gets its own audit trail.
    # The CHECK makes "a repair only lowers" hold even against a bug in the code that writes it;
    # that old_price is the stored peak is the writer's job, in the same transaction (t08).
    # No foreign key to hwm on purpose: the audit trail must outlive the peak it repaired. No
    # index: repairs are rare by design, and a table of a few rows needs none.
    """
    CREATE TABLE IF NOT EXISTS hwm_repairs (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        repaired_at TEXT NOT NULL,          -- ISO8601 UTC
        account_id  TEXT NOT NULL,
        symbol      TEXT NOT NULL,
        old_price   REAL NOT NULL,
        new_price   REAL NOT NULL CHECK (new_price > 0 AND new_price < old_price),
        repaired_by TEXT NOT NULL           -- who ran the command, at the host's terminal
    );
    """,
)

# Iter 3, t05 (PRD AC-08). When the position behind a peak stopped being held: set by the first
# successful reading that omits the symbol, NULL while it is held. A re-opened position is told from
# a continuing one by this, not by position_opened_at — which every peak written before this
# version leaves NULL, so it cannot also mean "closed".
SCHEMA_V3: tuple[str, ...] = (
    """
    ALTER TABLE hwm ADD COLUMN position_closed_at TEXT;
    """,
)

# Iter 4, t04. Contract: docs/modules/signals/features/iter4-insider-signals/data-model.md § state.db version 4.
# ADR 0013: congressional trades live in disclosures.db. The table never had a writer, so nothing
# is lost; its two indexes go with it.
SCHEMA_V4: tuple[str, ...] = (
    """
    DROP TABLE IF EXISTS ct_signals;
    """,
)


# Iter 6, t03. Contract: docs/modules/dashboard/features/iter6-dashboard/data-model.md § state.db version 5.
SCHEMA_V5: tuple[str, ...] = (
    # The broker's own time for a price (ADR 0010), so the dashboard shows when a price was, not
    # when it was read (PRD AC-09). NULL before this version, and when the broker gives no time.
    """
    ALTER TABLE positions_history ADD COLUMN price_as_of TEXT
        CHECK (price_as_of IS NULL OR last_price IS NOT NULL);
    """,
    # The same for the last accepted price, the one a row without a fresh price shows (AC-07).
    """
    ALTER TABLE hwm ADD COLUMN last_accepted_as_of TEXT
        CHECK (last_accepted_as_of IS NULL OR last_accepted_price IS NOT NULL);
    """,
    # The percent each held position's stop is computed with, and where it came from (ADR 0016,
    # 0017), within the settings' bounds. A row per position held; it goes with the position.
    """
    CREATE TABLE IF NOT EXISTS trail_in_force (
        account_id TEXT NOT NULL,
        symbol     TEXT NOT NULL,
        pct        REAL NOT NULL CHECK (pct >= 0.5 AND pct <= 50),
        source     TEXT NOT NULL CHECK (source IN ('DEFAULT', 'MINE')),
        since      TEXT NOT NULL,
        PRIMARY KEY (account_id, symbol)
    );
    """,
    # The value last refused on Mine per symbol, held or not, kept while it stays in the cell so a
    # refusal is recorded once (AC-05).
    """
    CREATE TABLE IF NOT EXISTS mine_refusals (
        account_id TEXT NOT NULL,
        symbol     TEXT NOT NULL,
        value      TEXT NOT NULL,
        since      TEXT NOT NULL,
        PRIMARY KEY (account_id, symbol)
    );
    """,
    # Every change of a percent in force, with the stop before and after (ADR 0017), as
    # hwm_repairs is for ADR 0007: a stop falls only by such a change or by a repair.
    """
    CREATE TABLE IF NOT EXISTS trail_changes (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        changed_at TEXT NOT NULL,
        run_id     INTEGER NOT NULL REFERENCES runs(id),
        account_id TEXT NOT NULL,
        symbol     TEXT NOT NULL,
        old_pct    REAL NOT NULL CHECK (old_pct >= 0.5 AND old_pct <= 50),
        old_source TEXT NOT NULL CHECK (old_source IN ('DEFAULT', 'MINE')),
        new_pct    REAL NOT NULL CHECK (new_pct >= 0.5 AND new_pct <= 50),
        new_source TEXT NOT NULL CHECK (new_source IN ('DEFAULT', 'MINE')),
        old_stop   REAL,
        new_stop   REAL,
        CHECK (old_pct <> new_pct OR old_source <> new_source)
    );
    """,
    # What the cycle has to say on the Log tab beyond its run (sad.md §8); event validated in code.
    """
    CREATE TABLE IF NOT EXISTS cycle_events (
        id     INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id INTEGER NOT NULL REFERENCES runs(id),
        at     TEXT NOT NULL,
        event  TEXT NOT NULL,
        level  TEXT NOT NULL CHECK (level IN ('info', 'warning', 'error', 'critical')),
        symbol TEXT,
        detail TEXT NOT NULL
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_cycle_events_at ON cycle_events(at);
    """,
    # How each tab fared in a run that got as far as publishing: OK or PARTIAL (sad.md §6).
    """
    CREATE TABLE IF NOT EXISTS run_tabs (
        run_id  INTEGER NOT NULL REFERENCES runs(id),
        tab     TEXT NOT NULL,
        outcome TEXT NOT NULL CHECK (outcome IN ('WRITTEN', 'NOT_WRITTEN')),
        reason  TEXT,
        PRIMARY KEY (run_id, tab),
        CHECK ((outcome = 'WRITTEN') = (reason IS NULL))
    );
    """,
)

# Iter 5 (candidates), t02. Contract: docs/modules/candidates/features/candidates/data-model.md § `state.db`: the rules.
# The user's two portfolio rules, read from the Rules tab as Mine's percent is (PRD AC-19).
SCHEMA_V6: tuple[str, ...] = (
    # The user's rules in force, one row per rule; a cleared cell deletes its row (AC-19).
    """
    CREATE TABLE rules_in_force (
        rule        TEXT PRIMARY KEY CHECK (rule IN ('MAX_PER_COMPANY', 'MAX_PER_INDUSTRY')),
        pct         REAL NOT NULL CHECK (pct >= 1 AND pct <= 100),
        since_run   INTEGER NOT NULL REFERENCES runs(id)
    );
    """,
    # Changes and refusals, for the Log tab, as trail_changes and mine_refusals are. `rule` is
    # checked in code (store.py).
    """
    CREATE TABLE rules_events (
        id          INTEGER PRIMARY KEY,
        run_id      INTEGER NOT NULL REFERENCES runs(id),
        rule        TEXT NOT NULL,
        kind        TEXT NOT NULL CHECK (kind IN ('CHANGED', 'REFUSED', 'UNREAD')),
        old_pct     REAL, new_pct REAL, value TEXT, reason TEXT
    );
    """,
)

# Iter 7, t04. Contract: docs/modules/dashboard/features/iter7-notifications/data-model.md § state.db version 7.
# ADR 0023: how many positions the run read from the broker, so that a reading with none closes no
# peak until the next reading confirms it. NULL on runs before this version and on runs that never
# read the broker.
SCHEMA_V7: tuple[str, ...] = (
    """
    ALTER TABLE runs ADD COLUMN positions_read INTEGER
        CHECK (positions_read IS NULL OR positions_read >= 0);
    """,
)

# Post-sale watch, t01. Contract: docs/modules/stops/features/post-sale-watch/data-model.md § state.db version 8.
# A stock the user sold and recorded on `Mine` is watched after the sale (ADR 0024): each sale's
# watch, what is told once about its typed values, and the broker's id of every holding read, which
# a quote of a sold stock is asked for by.
SCHEMA_V8: tuple[str, ...] = (
    """
    ALTER TABLE positions_history ADD COLUMN instrument_id INTEGER;
    """,
    """
    CREATE TABLE sold_watches (
        account_id     TEXT NOT NULL,
        symbol         TEXT NOT NULL,             -- normalized, as Mine's symbols are compared
        sold_on        TEXT NOT NULL,             -- New York date of the last reading that listed it
        sale_price     REAL NOT NULL CHECK (sale_price > 0),   -- Sold at, as typed
        avg_cost       REAL NOT NULL CHECK (avg_cost > 0),     -- Avg Cost, as typed
        split_ratio    REAL NOT NULL DEFAULT 1 CHECK (split_ratio > 0), -- typed values / this
        instrument_id  INTEGER,                   -- from the readings, or the first history
        exchange       TEXT,                      -- from disclosures.db issuers; NULL: quotes only
        history_on     TEXT,                      -- New York date of the last history read
        history_low    REAL CHECK (history_low IS NULL OR history_low > 0),
        history_low_on TEXT,                      -- the session it fell on
        quote_low      REAL CHECK (quote_low IS NULL OR quote_low > 0),
        quote_low_at   TEXT,                      -- UTC
        last_price     REAL CHECK (last_price IS NULL OR last_price > 0),
        last_price_at  TEXT,                      -- UTC, the broker's time when it gave one
        signalled_low  REAL,                      -- the low the last signal was sent at (AC-05)
        unpriced_since TEXT,                      -- UTC of the first cycle in a row without a price
        started_at     TEXT NOT NULL,             -- UTC
        ended_at       TEXT,                      -- UTC
        ended_why      TEXT CHECK (ended_why IS NULL OR ended_why IN ('CLEARED', 'HELD_AGAIN')),
        CHECK ((ended_at IS NULL) = (ended_why IS NULL)),
        PRIMARY KEY (account_id, symbol, sold_on)
    );
    """,
    """
    CREATE UNIQUE INDEX sold_watches_open ON sold_watches (account_id, symbol)
        WHERE ended_at IS NULL;
    """,
    """
    CREATE TABLE sold_refusals (
        account_id TEXT NOT NULL,
        symbol     TEXT NOT NULL,
        value      TEXT NOT NULL,
        since      TEXT NOT NULL,                 -- UTC
        PRIMARY KEY (account_id, symbol)
    );
    """,
)

# portfolio-progress (ADR 0027; docs/modules/dashboard/features/portfolio-progress/data-model.md, statement for
# statement — the test holds the two together): the broker's fills, the sales made of them, a point
# per session, the stop each reading published; sold_watches rebuilt to widen one CHECK.
SCHEMA_V9: tuple[str, ...] = (
    """
    ALTER TABLE positions_history ADD COLUMN rec_stop REAL CHECK (rec_stop IS NULL OR rec_stop > 0);
    """,
    """
    CREATE TABLE fills (
        account_id   TEXT NOT NULL,
        fill_key     TEXT NOT NULL,              -- the broker's execution id, or the natural key
        natural_key  TEXT NOT NULL,              -- symbol|UTC second|quantity|price|#n (data-model.md)
        symbol       TEXT NOT NULL,              -- normalized, as Mine's symbols are compared
        side         TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
        filled_at    TEXT NOT NULL,              -- UTC, to the second
        session      TEXT NOT NULL,              -- its New York date
        quantity     REAL NOT NULL CHECK (quantity > 0),
        price        REAL NOT NULL CHECK (price > 0),
        commission   REAL NOT NULL CHECK (commission >= 0),   -- the broker's, as a cost
        realized     REAL,                       -- the broker's realized profit; NULL for a buy
        source       TEXT NOT NULL CHECK (source IN ('BROKER', 'STATEMENT')),
        sold_on      TEXT,                       -- the sale it belongs to, or a re-buy ends; NULL else
        seen_at      TEXT NOT NULL,              -- UTC of the cycle or import that stored it
        PRIMARY KEY (account_id, fill_key)
    );
    """,
    """
    CREATE UNIQUE INDEX fills_natural ON fills (account_id, natural_key);
    """,
    """
    CREATE INDEX fills_by_session ON fills (account_id, session);
    """,
    """
    CREATE TABLE sales (
        account_id     TEXT NOT NULL,
        symbol         TEXT NOT NULL,
        sold_on        TEXT NOT NULL,            -- New York date of its fills; typed: the day it left
        source         TEXT NOT NULL CHECK (source IN ('BROKER', 'STATEMENT', 'TYPED')),
        kind           TEXT NOT NULL CHECK (kind IN ('PART', 'FULL', 'BOUGHT_BACK')),
        quantity       REAL NOT NULL CHECK (quantity > 0),
        net_price      REAL NOT NULL CHECK (net_price > 0),   -- fills' weighted price less commissions
        commission     REAL NOT NULL CHECK (commission >= 0),
        realized       REAL NOT NULL,            -- the broker's figures summed; typed: computed, marked
        avg_cost       REAL CHECK (avg_cost IS NULL OR avg_cost > 0),     -- at the last listing reading
        held_before    REAL CHECK (held_before IS NULL OR held_before > 0),
        rec_stop       REAL CHECK (rec_stop IS NULL OR rec_stop > 0),     -- at that reading; NULL: unknown
        split_ratio    REAL NOT NULL DEFAULT 1 CHECK (split_ratio > 0),   -- the sale's prices / the history's
        rebuy_price    REAL CHECK (rebuy_price IS NULL OR rebuy_price > 0),
        rebuy_on       TEXT,
        pending_close  REAL CHECK (pending_close IS NULL OR pending_close > 0), -- last close shown
        pending_on     TEXT,
        verdict_price  REAL CHECK (verdict_price IS NULL OR verdict_price > 0),
        verdict        REAL,                     -- (net_price - verdict_price) x quantity
        verdict_on     TEXT,                     -- the session it was fixed
        first_seen_at  TEXT NOT NULL,            -- UTC
        CHECK ((verdict IS NULL) = (verdict_on IS NULL) AND (verdict IS NULL) = (verdict_price IS NULL)),
        CHECK ((rebuy_price IS NULL) = (rebuy_on IS NULL)),
        CHECK (kind <> 'BOUGHT_BACK' OR rebuy_price IS NOT NULL),
        CHECK (kind <> 'PART' OR rebuy_price IS NULL),
        CHECK ((pending_close IS NULL) = (pending_on IS NULL)),
        PRIMARY KEY (account_id, symbol, sold_on)
    );
    """,
    """
    CREATE TABLE session_points (
        account_id      TEXT NOT NULL,
        session         TEXT NOT NULL,           -- New York date
        realized_total  REAL NOT NULL,           -- every sale's realized profit to this close
        held_profit     REAL NOT NULL,           -- sum of (close - broker's average cost) x quantity
        value_at_close  REAL NOT NULL CHECK (value_at_close >= 0),
        flows_in        REAL NOT NULL CHECK (flows_in >= 0),    -- the session's buys with commissions
        flows_out       REAL NOT NULL CHECK (flows_out >= 0),   -- its sells less commissions
        period_factor   REAL CHECK (period_factor IS NULL OR period_factor > 0),     -- NULL: not known
        benchmark_close REAL CHECK (benchmark_close IS NULL OR benchmark_close > 0), -- SPY, split-restated
        made_by         TEXT NOT NULL DEFAULT 'CYCLE' CHECK (made_by IN ('CYCLE', 'FILLED')),
        written_at      TEXT NOT NULL,           -- UTC
        PRIMARY KEY (account_id, session)
    );
    """,
    """
    CREATE TABLE point_holdings (
        account_id   TEXT NOT NULL,
        session      TEXT NOT NULL,              -- the point's New York date
        symbol       TEXT NOT NULL,              -- normalized, as Mine's symbols are compared
        quantity     REAL NOT NULL CHECK (quantity > 0),
        avg_cost     REAL NOT NULL CHECK (avg_cost > 0),       -- the broker's, at that reading
        close_price  REAL NOT NULL CHECK (close_price > 0),    -- the price the point was made at
        PRIMARY KEY (account_id, session, symbol)
    );
    """,
    """
    CREATE TABLE sold_watches_v9 (
        account_id     TEXT NOT NULL,
        symbol         TEXT NOT NULL,             -- normalized, as Mine's symbols are compared
        sold_on        TEXT NOT NULL,             -- New York date of the last reading that listed it
        sale_price     REAL NOT NULL CHECK (sale_price > 0),   -- the broker's net, or Sold at typed
        avg_cost       REAL NOT NULL CHECK (avg_cost > 0),     -- the broker's, or Avg Cost typed
        split_ratio    REAL NOT NULL DEFAULT 1 CHECK (split_ratio > 0), -- those values / this
        instrument_id  INTEGER,                   -- from the readings, or the first history
        exchange       TEXT,                      -- from disclosures.db issuers; NULL: quotes only
        history_on     TEXT,                      -- New York date of the last history read
        history_low    REAL CHECK (history_low IS NULL OR history_low > 0),
        history_low_on TEXT,                      -- the session it fell on
        quote_low      REAL CHECK (quote_low IS NULL OR quote_low > 0),
        quote_low_at   TEXT,                      -- UTC
        last_price     REAL CHECK (last_price IS NULL OR last_price > 0),
        last_price_at  TEXT,                      -- UTC, the broker's time when it gave one
        signalled_low  REAL,                      -- the low the last signal was sent at (AC-05)
        unpriced_since TEXT,                      -- UTC of the first cycle in a row without a price
        started_at     TEXT NOT NULL,             -- UTC
        ended_at       TEXT,                      -- UTC
        ended_why      TEXT CHECK (ended_why IS NULL
                                   OR ended_why IN ('CLEARED', 'HELD_AGAIN', 'SWITCHED_OFF')),
        CHECK ((ended_at IS NULL) = (ended_why IS NULL)),
        PRIMARY KEY (account_id, symbol, sold_on)
    );
    """,
    """
    INSERT INTO sold_watches_v9 (account_id, symbol, sold_on, sale_price, avg_cost, split_ratio,
                                 instrument_id, exchange, history_on, history_low, history_low_on,
                                 quote_low, quote_low_at, last_price, last_price_at, signalled_low,
                                 unpriced_since, started_at, ended_at, ended_why)
    SELECT account_id, symbol, sold_on, sale_price, avg_cost, split_ratio, instrument_id, exchange,
           history_on, history_low, history_low_on, quote_low, quote_low_at, last_price,
           last_price_at, signalled_low, unpriced_since, started_at, ended_at, ended_why
    FROM sold_watches;
    """,
    """
    DROP TABLE sold_watches;
    """,
    """
    ALTER TABLE sold_watches_v9 RENAME TO sold_watches;
    """,
    """
    CREATE UNIQUE INDEX sold_watches_open ON sold_watches (account_id, symbol)
        WHERE ended_at IS NULL;
    """,
)

# ------------------------------------------------------------------------------ disclosures.db
# A second file with its own chain of versions (ADR 0013): filings, prices, congressional trades
# and verdicts. Contract: docs/modules/signals/features/iter4-insider-signals/data-model.md § disclosures.db
# version 1, statement for statement; the test holds the two together.
#
# Three layers (data-model.md): facts are written once, by the source's own key; derived rows are
# keyed by method version; lines and verdicts are only ever added (ADR 0014). A CHECK guards only an
# invariant that will not change: lists that may grow with a later method version — sources,
# exclusion reasons — are validated in code, because SQLite cannot alter a CHECK without rebuilding
# the table.

DISCLOSURES_SCHEMA_VERSION = 3

DISCLOSURES_V1: tuple[str, ...] = (
    # ---------------------------------------------------------------- collections and checks
    """
    CREATE TABLE IF NOT EXISTS schema_version (
        version    INTEGER PRIMARY KEY,
        applied_at TEXT NOT NULL                -- ISO8601 UTC
    );
    """,
    # One daily pass over the sources (CONTEXT.md: collection). OK when every source that is on
    # succeeded (sad.md §8); a stable list, so a CHECK.
    """
    CREATE TABLE IF NOT EXISTS collections (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        started_at  TEXT NOT NULL,
        finished_at TEXT,
        status      TEXT NOT NULL CHECK (status IN ('RUNNING', 'OK', 'FAILED'))
    );
    """,
    # One attempt at one source (CONTEXT.md: check). `source` is validated in code: the list grows
    # if a source is added. A failed or switched-off check always says why; a successful one always
    # says how many new items it brought (PRD AC-13: "N new since [previous check]", N shown even at
    # 0). `covered_through` is the source's own cursor — the last daily index read, the last report
    # date — so the next collection asks for everything after it and skips nothing.
    """
    CREATE TABLE IF NOT EXISTS checks (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        collection_id   INTEGER NOT NULL REFERENCES collections(id),
        source          TEXT NOT NULL,
        checked_at      TEXT NOT NULL,
        outcome         TEXT NOT NULL CHECK (outcome IN ('OK', 'FAILED', 'OFF')),
        reason          TEXT,
        new_items       INTEGER,
        covered_through TEXT,
        CHECK ((outcome = 'OK') = (reason IS NULL)),
        CHECK ((outcome = 'OK') = (new_items IS NOT NULL))
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_checks_source_time ON checks(source, checked_at);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_checks_collection  ON checks(collection_id);
    """,
    # The quarterly bulk sets already loaded, so a first backfill that dies resumes at the next one.
    """
    CREATE TABLE IF NOT EXISTS bulk_quarters (
        quarter    TEXT PRIMARY KEY,            -- '2013Q1'
        loaded_at  TEXT NOT NULL,
        trade_rows INTEGER NOT NULL
    );
    """,
    # ------------------------------------------------ companies, insiders, filings, purchases
    # A company by the SEC's identifier, never by its ticker (sad.md §4). `ticker` is what the SEC's
    # current map lists; NULL means vanished (CONTEXT.md: living / vanished company). Updated in
    # place when a later map changes it — `map_date` says which map the row reflects.
    """
    CREATE TABLE IF NOT EXISTS issuers (
        cik      TEXT PRIMARY KEY,              -- ten digits, zero-padded
        name     TEXT NOT NULL,
        ticker   TEXT,
        exchange TEXT,                          -- primary exchange from the same map
        map_date TEXT NOT NULL
    );
    """,
    # Directors and officers only (CONTEXT.md: insider purchase). An owner of more than 10% who is
    # neither is never stored.
    """
    CREATE TABLE IF NOT EXISTS insiders (
        cik  TEXT PRIMARY KEY,
        name TEXT NOT NULL
    );
    """,
    # A Form 4 or 4/A. `accepted_at` is when it became public (PRD AC-03); history loaded from the
    # quarterly sets has none until it is fetched per filing (research §3), hence nullable.
    # `first_seen_at` is when the agent first stored it — PRD N1 is measured from the pair.
    """
    CREATE TABLE IF NOT EXISTS filings (
        accession     TEXT PRIMARY KEY,         -- '0001234567-24-000123'
        issuer_cik    TEXT NOT NULL REFERENCES issuers(cik),
        form_type     TEXT NOT NULL CHECK (form_type IN ('4', '4/A')),
        filed_date    TEXT NOT NULL,
        accepted_at   TEXT,
        first_seen_at TEXT NOT NULL
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_filings_issuer ON filings(issuer_cik);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_filings_unaccepted ON filings(accession) WHERE accepted_at IS NULL;
    """,
    # One open-market purchase line (code P) by a director or officer, as filed. Kept even when it
    # will be excluded — every exclusion is counted (PRD US-07) — so `price` may be missing or zero
    # here and is judged in code. `footnotes` holds the text attached to the line, for the offering
    # check (PRD AC-04). `held_in_paper` is the "held in the paper account" mark at first record
    # (PRD AC-08); NULL when the broker could not be read that day.
    """
    CREATE TABLE IF NOT EXISTS purchases (
        id               INTEGER PRIMARY KEY AUTOINCREMENT,
        accession        TEXT NOT NULL REFERENCES filings(accession),
        line_no          INTEGER NOT NULL,
        owner_cik        TEXT NOT NULL REFERENCES insiders(cik),
        role             TEXT NOT NULL CHECK (role IN ('DIRECTOR', 'OFFICER', 'BOTH')),
        transaction_date TEXT NOT NULL,
        shares           REAL NOT NULL,
        price            REAL,
        ticker_as_filed  TEXT,
        footnotes        TEXT,
        held_in_paper    INTEGER CHECK (held_in_paper IN (0, 1)),
        UNIQUE (accession, line_no)
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_purchases_owner ON purchases(owner_cik);
    """,
    # The months in which an insider made any open-market trade, purchase or sale. This is all the
    # labels need (CONTEXT.md: opportunistic / routine / unclassified insider); keeping every sale
    # in full would multiply the file for data out of scope (PRD §3). Owner-approved, 2026-10-11.
    """
    CREATE TABLE IF NOT EXISTS trade_months (
        owner_cik TEXT NOT NULL REFERENCES insiders(cik),
        year      INTEGER NOT NULL,
        month     INTEGER NOT NULL CHECK (month BETWEEN 1 AND 12),
        PRIMARY KEY (owner_cik, year, month)
    );
    """,
    # ------------------------------------------------------------- prices and company size
    # Daily prices: for companies only the days the method needs, for the two index funds every
    # session — their history is the session calendar (CONTEXT.md: session). `instrument` is an
    # issuer's CIK or an index fund's ticker ('SPY', 'IWM').
    #
    # Adjusted prices are restated by the source after every split and dividend, so two adjusted
    # prices are comparable only when fetched together: an outcome is always computed from one
    # fetch covering its entry and exit, for the stock and the index alike (data-model.md rule
    # R-1). Raw prices, as traded, are what the day-range check and market value need; NULL when
    # the source does not give them — the broker never does (t01). Split prices are restated for
    # splits only, as of the fetch: the broker's TRADES bars, never stored as raw (rule R-2).
    #
    # One row per source: a company the broker prices may also be priced as traded by the free
    # source for one purchase (R-2), and the two rows of one session never mix into one outcome.
    """
    CREATE TABLE IF NOT EXISTS daily_bars (
        instrument  TEXT NOT NULL,
        session     TEXT NOT NULL,               -- YYYY-MM-DD, New York
        raw_open    REAL,
        raw_high    REAL,
        raw_low     REAL,
        raw_close   REAL,
        split_open  REAL,
        split_high  REAL,
        split_low   REAL,
        split_close REAL,
        adj_open    REAL NOT NULL,
        adj_close   REAL NOT NULL,
        source      TEXT NOT NULL,               -- validated in code: 'BROKER' | 'TIINGO'
        fetched_at  TEXT NOT NULL,               -- the adjustment basis
        PRIMARY KEY (instrument, session, source)
    );
    """,
    # Shares outstanding as the company last reported them to the SEC, for the size class
    # (sad.md §8). Market value = shares × the previous session's raw close. "Reported before the
    # purchase" means filed before it: a count is public from its filing date, not its cover date. A
    # correction — a 10-Q/A for the same cover date — is its own row, public from its own filing.
    # The count is the cover page's; a report with none there gives its balance sheet's, dated at
    # the period's end (tracker O16), and `basis` says which.
    """
    CREATE TABLE IF NOT EXISTS shares_outstanding (
        issuer_cik TEXT NOT NULL REFERENCES issuers(cik),
        as_of      TEXT NOT NULL,                -- the count's own date: the cover's, or the period's end
        shares     REAL NOT NULL CHECK (shares > 0),
        accession  TEXT,                         -- the 10-K or 10-Q it came from; not a Form 4
        filed_date TEXT NOT NULL,                -- when that report reached the SEC, days after as_of
        basis      TEXT NOT NULL CHECK (basis IN ('COVER', 'BALANCE_SHEET')),
        fetched_at TEXT NOT NULL,
        PRIMARY KEY (issuer_cik, as_of, filed_date)
    );
    """,
    # The free price source allows so many distinct symbols a calendar month — 500 on its free plan
    # (PRD N5; the plans: t25). A symbol is counted the first time it is requested in a month; the
    # count is checked before every request.
    """
    CREATE TABLE IF NOT EXISTS price_symbol_months (
        month              TEXT NOT NULL,        -- 'YYYY-MM', UTC
        symbol             TEXT NOT NULL,
        first_requested_at TEXT NOT NULL,
        PRIMARY KEY (month, symbol)
    );
    """,
    # ------------------------------------------------------------------ congressional trades
    # One report as published, kept in the archive (sad.md §8). `doc_id` carries its chamber —
    # 'HOUSE:20012345' — so two chambers' ids never collide. An unreadable scan is stored with
    # readable = 0 and counted, never dropped (sad.md §11 R9).
    """
    CREATE TABLE IF NOT EXISTS congressional_reports (
        doc_id        TEXT PRIMARY KEY,
        chamber       TEXT NOT NULL CHECK (chamber IN ('HOUSE', 'SENATE')),
        member        TEXT NOT NULL,
        disclosed_on  TEXT NOT NULL,
        first_seen_at TEXT NOT NULL,
        archive_path  TEXT NOT NULL,             -- relative to data/archive/
        readable      INTEGER NOT NULL CHECK (readable IN (0, 1))
    );
    """,
    # One trade line of a report (CONTEXT.md: congressional trade). Its disclosure date and first
    # sighting come from the report; its freshness tier is computed on display, never stored,
    # because the thresholds are settings (PRD AC-09).
    """
    CREATE TABLE IF NOT EXISTS congressional_trades (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        doc_id      TEXT NOT NULL REFERENCES congressional_reports(doc_id),
        line_no     INTEGER NOT NULL,
        asset       TEXT NOT NULL,               -- as written
        ticker      TEXT,
        side        TEXT NOT NULL,               -- validated in code: BUY | SELL | EXCHANGE
        size_bucket TEXT NOT NULL,               -- the published band, as written
        traded_on   TEXT NOT NULL,
        UNIQUE (doc_id, line_no)
    );
    """,
    # -------------------------------------------------------------- derived, per method version
    # An insider's label for one calendar year, from the three before it (CONTEXT.md).
    """
    CREATE TABLE IF NOT EXISTS insider_labels (
        owner_cik      TEXT NOT NULL REFERENCES insiders(cik),
        year           INTEGER NOT NULL,
        method_version INTEGER NOT NULL,
        label          TEXT NOT NULL CHECK (label IN ('OPPORTUNISTIC', 'ROUTINE', 'UNCLASSIFIED')),
        PRIMARY KEY (owner_cik, year, method_version)
    );
    """,
    # Why a purchase was left out under a method version — the first reason that applies (PRD
    # US-07). Reasons in version 1, validated in code: NOT_A_PRICE, AMENDED, OFFERING_WORDS,
    # COMPANY_PLAN, NO_COMPANY, DATED_AFTER_FILING, NOT_A_SESSION, OUTSIDE_DAY_RANGE.
    """
    CREATE TABLE IF NOT EXISTS purchase_exclusions (
        purchase_id    INTEGER NOT NULL REFERENCES purchases(id),
        method_version INTEGER NOT NULL,
        reason         TEXT NOT NULL,
        decided_at     TEXT NOT NULL,
        PRIMARY KEY (purchase_id, method_version)
    );
    """,
    # The unit that is scored: one company, one entry session, one label (sad.md §8).
    # Opportunistic and routine only — unclassified purchases are counted, never priced
    # (sad.md §4). `first_price` is the entry open as first recorded, live (PRD US-04); the outcome
    # uses `entry_adj` from the fetch that also gave `exit_adj` (rule R-1). A signal is either
    # scored or excluded, never both.
    # A vanished company that stopped trading before its exit session is scored at its last
    # session's close, and the index over the same span: `exit_session` is then that session and
    # `early_exit` is 1 (owner's decision, tracker O12). Set with the outcome; NULL without one.
    """
    CREATE TABLE IF NOT EXISTS signals (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        method_version  INTEGER NOT NULL,
        issuer_cik      TEXT NOT NULL REFERENCES issuers(cik),
        label           TEXT NOT NULL CHECK (label IN ('OPPORTUNISTIC', 'ROUTINE')),
        entry_session   TEXT NOT NULL,
        living          INTEGER NOT NULL CHECK (living IN (0, 1)),
        first_price     REAL,
        first_price_at  TEXT,
        size_class      TEXT CHECK (size_class IN ('LARGE', 'SMALL')),
        exit_session    TEXT,
        early_exit      INTEGER CHECK (early_exit IN (0, 1)),
        entry_adj       REAL,
        exit_adj        REAL,
        index_entry_adj REAL,
        index_exit_adj  REAL,
        outcome         REAL,                    -- stock's change minus the index's, as a fraction
        excluded_reason TEXT,                    -- validated in code: NO_SIZE_CLASS | NO_PRICE
        scored_at       TEXT,
        UNIQUE (method_version, issuer_cik, entry_session, label),
        CHECK (outcome IS NULL OR excluded_reason IS NULL)
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_signals_issuer ON signals(issuer_cik);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_signals_open
        ON signals(method_version, entry_session) WHERE outcome IS NULL AND excluded_reason IS NULL;
    """,
    """
    CREATE TABLE IF NOT EXISTS signal_purchases (
        signal_id   INTEGER NOT NULL REFERENCES signals(id),
        purchase_id INTEGER NOT NULL REFERENCES purchases(id),
        PRIMARY KEY (signal_id, purchase_id)
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_signal_purchases_purchase ON signal_purchases(purchase_id);
    """,
    # -------------------------------------------------------------------- lines and verdicts
    # The owner's pass/fail line (CONTEXT.md), recorded by `make set-line` (ADR 0014). Never
    # updated: a new line is a new row. 0.0025 means +0.25% over 30 days.
    """
    CREATE TABLE IF NOT EXISTS lines (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        threshold   REAL NOT NULL,
        recorded_at TEXT NOT NULL,
        recorded_by TEXT NOT NULL                -- who ran the command, at the host's terminal
    );
    """,
    # A stored snapshot, formed by each collection and by each new line (sad.md §6). Two per
    # snapshot: living stocks only, and all (PRD AC-12). No line means no verdict — and no averages
    # either (PRD AC-02 as amended): the CHECK below ties the verdict to the line; that
    # verdict_stats has no mean without one is the writer's job (rule R-3), since a CHECK cannot
    # read another table.
    """
    CREATE TABLE IF NOT EXISTS verdicts (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        formed_at      TEXT NOT NULL,
        method_version INTEGER NOT NULL,
        line_id        INTEGER REFERENCES lines(id),
        scope          TEXT NOT NULL CHECK (scope IN ('LIVING', 'ALL')),
        verdict        TEXT CHECK (verdict IN ('WORKS', 'DOES_NOT_WORK', 'CANNOT_TELL', 'MEASUREMENT_SUSPECT')),
        unclassified   INTEGER NOT NULL,
        unpriced       INTEGER NOT NULL,
        CHECK ((line_id IS NULL) = (verdict IS NULL))
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_verdicts_formed ON verdicts(formed_at);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_verdicts_line   ON verdicts(line_id);
    """,
    # Per label and size class: overall, large, small (sad.md §8). `mean` and `margin` are NULL
    # when the verdict has no line; the code that writes them checks the verdict's line_id.
    """
    CREATE TABLE IF NOT EXISTS verdict_stats (
        verdict_id INTEGER NOT NULL REFERENCES verdicts(id),
        label      TEXT NOT NULL CHECK (label IN ('OPPORTUNISTIC', 'ROUTINE')),
        size_class TEXT NOT NULL CHECK (size_class IN ('ALL', 'LARGE', 'SMALL')),
        signals    INTEGER NOT NULL,
        purchases  INTEGER NOT NULL,              -- the purchases those signals group
        early_exits INTEGER NOT NULL,             -- of the signals, scored at an early exit (O12)
        months     INTEGER NOT NULL,
        mean       REAL,
        margin     REAL,                          -- half-width of the 95% interval
        PRIMARY KEY (verdict_id, label, size_class),
        CHECK ((mean IS NULL) = (margin IS NULL))
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS verdict_exclusions (
        verdict_id INTEGER NOT NULL REFERENCES verdicts(id),
        reason     TEXT NOT NULL,
        purchases  INTEGER NOT NULL,
        PRIMARY KEY (verdict_id, reason)
    );
    """,
)


# Iter 6, t03. Contract: docs/modules/dashboard/features/iter6-dashboard/data-model.md § disclosures.db version 2.
DISCLOSURES_V2: tuple[str, ...] = (
    # A collection killed without its handler stays RUNNING: this tells dead from at work (t13).
    """
    ALTER TABLE collections ADD COLUMN alive_at TEXT;
    """,
    # The calendar as last read, replaced whole on each successful read, one row per symbol and
    # date; time_of_day validated in code, since the source may add words (sad.md §6).
    """
    CREATE TABLE IF NOT EXISTS earnings_calendar (
        symbol             TEXT NOT NULL,
        report_date        TEXT NOT NULL,
        time_of_day        TEXT,
        fiscal_date_ending TEXT,
        read_on            TEXT NOT NULL,
        PRIMARY KEY (symbol, report_date)
    );
    """,
)


# Iter 4, t26. Contract: docs/modules/signals/features/iter4-insider-signals/data-model.md § disclosures.db version 3.
DISCLOSURES_V3: tuple[str, ...] = (
    # Method version 2 judges the verdict on the opportunistic signals' lead over routine ones of the
    # same month and size class (ADR 0018): per size class, what it compared and — only once a line
    # exists — the lead and its margin. A verdict of version 1 has none of these rows.
    """
    CREATE TABLE IF NOT EXISTS verdict_leads (
        verdict_id INTEGER NOT NULL REFERENCES verdicts(id),
        size_class TEXT NOT NULL CHECK (size_class IN ('ALL', 'LARGE', 'SMALL')),
        signals    INTEGER NOT NULL,              -- opportunistic signals compared
        control_signals INTEGER NOT NULL,         -- routine signals compared
        months     INTEGER NOT NULL,              -- calendar months with a month and size of both
        mean       REAL,                          -- opportunistic less routine, within month and size
        margin     REAL,                          -- half-width of the 95% interval
        PRIMARY KEY (verdict_id, size_class),
        CHECK ((mean IS NULL) = (margin IS NULL))
    );
    """,
)


# ------------------------------------------------------------------------------- candidates.db
# A third file with its own chain of versions, for ADR 0013's reason: one writer — the monthly
# selection — and a schema that moves at its own pace (candidates sad §4). The hourly cycle reads it
# read-only. Contract: docs/modules/candidates/features/candidates/data-model.md § `candidates.db` version 1, statement
# for statement; the test holds the two together. The rules a schema cannot hold are the store's
# (candidate_store.py; data-model.md § Rules the stores keep that a schema cannot).

CANDIDATES_SCHEMA_VERSION = 4

CANDIDATES_V1: tuple[str, ...] = (
    # The migration runner's own table, the shape the other two files have.
    """
    CREATE TABLE schema_version (
        version    INTEGER PRIMARY KEY,
        applied_at TEXT NOT NULL                         -- UTC ISO-8601
    );
    """,
    # One row per selection attempted: the funnel and why it failed, if it did.
    """
    CREATE TABLE selections (
        id            INTEGER PRIMARY KEY,
        started_at    TEXT NOT NULL,                     -- UTC ISO-8601
        finished_at   TEXT,
        status        TEXT NOT NULL CHECK (status IN ('RUNNING', 'OK', 'FAILED')),
        reason        TEXT,                              -- why it failed
        month         TEXT NOT NULL,                     -- 'YYYY-MM' it is the selection of
        universe      INTEGER, healthy INTEGER, priced INTEGER, reasonable INTEGER, shown INTEGER,
        median_pe     REAL, median_pfcf REAL,
        method        TEXT NOT NULL                      -- the thresholds in force, as JSON (T1–T8)
    );
    """,
    # Why companies left at stage 1, by check: failed and unknown apart (AC-03).
    """
    CREATE TABLE selection_failures (
        selection_id  INTEGER NOT NULL REFERENCES selections(id),
        check_name    TEXT NOT NULL,                     -- 'roc', 'margin', 'debt', 'fcf', 'revenue',
                                                         -- 'warning:going_concern', ..., 'size', 'trading'
        failed        INTEGER NOT NULL,
        unknown       INTEGER NOT NULL,
        PRIMARY KEY (selection_id, check_name)
    );
    """,
    # Every company in the universe of a selection, with its industry: the cycle's SIC for holdings.
    """
    CREATE TABLE companies (
        selection_id  INTEGER NOT NULL REFERENCES selections(id),
        cik           TEXT NOT NULL CHECK (length(cik) = 10),
        ticker        TEXT NOT NULL,
        name          TEXT NOT NULL,
        exchange      TEXT NOT NULL,
        sic           INTEGER,                           -- NULL: the SEC gives none
        PRIMARY KEY (selection_id, cik)
    );
    """,
    # The rows shown: rank 1 is the cheapest by P/E.
    """
    CREATE TABLE candidates (
        selection_id  INTEGER NOT NULL REFERENCES selections(id),
        rank          INTEGER NOT NULL CHECK (rank >= 1),
        cik           TEXT NOT NULL,
        ticker        TEXT NOT NULL,
        price         REAL NOT NULL, price_session TEXT NOT NULL, price_source TEXT NOT NULL
                      CHECK (price_source IN ('BROKER', 'TIINGO')),
        market_value  REAL NOT NULL,
        pe            REAL, pfcf REAL,                   -- at least one below its median (AC-04)
        roc           REAL NOT NULL, margin REAL NOT NULL, margin_avg5 REAL NOT NULL,
        net_debt_to_ebitda REAL,                         -- negative: net cash; NULL: net cash, no
                                                         -- earnings above zero to divide by
        fcf_years     INTEGER NOT NULL CHECK (fcf_years >= 0), -- of the settings' fcf_years (T5)
        revenue_growth5 REAL,                            -- a fraction over five years; NULL: no
                                                         -- revenue above zero five years before
        tenk_url      TEXT NOT NULL,                     -- the latest 10-K's document
        newest_filed  TEXT NOT NULL,                     -- the newest filing date among the figures used
        figures       TEXT NOT NULL,                     -- each figure with its accession, form, filed: JSON
        PRIMARY KEY (selection_id, rank),
        UNIQUE (selection_id, cik)
    );
    """,
    # Warning signs found after a selection (AC-11), and from step 2 Claude's notes (AC-15).
    """
    CREATE TABLE findings (
        id            INTEGER PRIMARY KEY,
        selection_id  INTEGER NOT NULL REFERENCES selections(id),
        cik           TEXT NOT NULL,
        kind          TEXT NOT NULL CHECK (kind IN ('WARNING', 'NOTE')),
        what          TEXT NOT NULL,
        filing_url    TEXT NOT NULL,
        filed         TEXT NOT NULL,
        found_at      TEXT NOT NULL,
        quote         TEXT,                              -- step 2: found word for word in the filing
        UNIQUE (selection_id, cik, kind, filing_url, what)
    );
    """,
)

# Version 2 (candidates-additions drop 1, PRD AC-01 - AC-05): each candidate's dividend and growth,
# worked out on selection day. NULL on rows of a selection made before it: the tab says "from the next
# selection". Contract: docs/modules/candidates/features/candidates-additions/data-model.md § `candidates.db` version 2 —
# drop 1. The columns are appended, so `Candidate`'s six new fields come last, in this order.
CANDIDATES_V2: tuple[str, ...] = (
    """
    ALTER TABLE candidates ADD COLUMN dividend TEXT
        CHECK (dividend IS NULL OR dividend IN ('YES', 'NO', 'UNKNOWN'));
    """,
    "ALTER TABLE candidates ADD COLUMN dividend_yield REAL;",  # a fraction; NULL unless YES
    # CUT wins when both hold (sad.md §8).
    """
    ALTER TABLE candidates ADD COLUMN dividend_mark TEXT
        CHECK (dividend_mark IS NULL OR dividend_mark IN ('ONE_OFF', 'CUT'));
    """,
    "ALTER TABLE candidates ADD COLUMN revenue_growth1 REAL;",  # the last fiscal year
    "ALTER TABLE candidates ADD COLUMN revenue_cagr3 REAL;",  # compound, a year, over three
    """
    ALTER TABLE candidates ADD COLUMN growth_label TEXT
        CHECK (growth_label IS NULL OR growth_label IN ('GROWING', 'STEADY', 'SHRINKING'));
    """,
)

# Version 3 (candidates-additions drop 1, t04; PRD AC-05): why a growth figure is NULL — too few
# fiscal years, or a revenue unknown or not above zero — so the row says which. Its own version, not
# an edit of version 2, which was merged (ADR 0004). Contract: data-model.md § `candidates.db`
# version 3 — drop 1, the growth reasons. Appended after version 2's, `Candidate`'s two last fields.
CANDIDATES_V3: tuple[str, ...] = (
    """
    ALTER TABLE candidates ADD COLUMN revenue_growth1_why TEXT
        CHECK (revenue_growth1_why IS NULL OR revenue_growth1_why IN ('TOO_FEW_YEARS', 'UNKNOWN'));
    """,
    """
    ALTER TABLE candidates ADD COLUMN revenue_cagr3_why TEXT
        CHECK (revenue_cagr3_why IS NULL OR revenue_cagr3_why IN ('TOO_FEW_YEARS', 'UNKNOWN'));
    """,
)

# Version 4 (candidates-additions drop 2, PRD AC-06 - AC-15): the report conclusion. Conclusions
# are kept by company and quarter, across selections — the row shows its company's latest; Alpha
# Vantage's answers by ticker and quarter, so a retried run never asks twice; and every request to
# it, so a run counts the day's (N3). `findings` gains the kind REPORT: SQLite
# cannot widen a CHECK in place, so the table is rebuilt, its rows and ids kept; nothing refers to it.
# Contract: docs/modules/candidates/features/candidates-additions/data-model.md § `candidates.db` version 4 — drop 2.
# The rules a schema cannot hold — shown_at moving with a state, the count of three — the store's.
CANDIDATES_V4: tuple[str, ...] = (
    """
    CREATE TABLE report_conclusions (
        cik                  TEXT NOT NULL,
        period_end           TEXT NOT NULL,          -- the quarter's end, as the filing gives it
        ticker               TEXT NOT NULL,          -- as the selection showed it; what the
                                                     -- source is asked
        quarter              TEXT NOT NULL,          -- 'Q3 FY2026'
        form                 TEXT NOT NULL CHECK (form IN ('10-Q', '10-K', '10-Q/A', '10-K/A')),
        accession            TEXT NOT NULL,          -- the report the quarter's figures came from
        report_url           TEXT NOT NULL,
        filed                TEXT NOT NULL,          -- the report's filing date
        announced            TEXT,                   -- NULL: no 8-K item 2.02, no reported day
        announced_from       TEXT
            CHECK (announced_from IS NULL OR announced_from IN ('8-K', 'ALPHA_VANTAGE')),
        days                 INTEGER,                -- the quarter's length: the long-quarter mark
        days_before          INTEGER,                -- the year-before quarter's
        revenue              REAL, revenue_before REAL,
        operating_income     REAL, operating_income_before REAL,
        revenue_state        TEXT NOT NULL
            CHECK (revenue_state IN ('IMPROVED', 'UNCHANGED', 'WORSE', 'PENDING', 'UNKNOWN')),
        margin_state         TEXT NOT NULL
            CHECK (margin_state IN ('IMPROVED', 'UNCHANGED', 'WORSE', 'PENDING', 'UNKNOWN')),
        facts_pending_since  TEXT,                   -- UTC: the figures not readable yet (AC-12)
        facts_misses         INTEGER NOT NULL DEFAULT 0 CHECK (facts_misses >= 0),
                                                     -- days the facts were read without the quarter
        eps_reported         REAL,                   -- Alpha Vantage, on the estimate's basis
        eps_estimate         REAL,
        eps_state            TEXT NOT NULL
            CHECK (eps_state IN ('IMPROVED', 'UNCHANGED', 'WORSE', 'PENDING', 'NO_ESTIMATE')),
        eps_read_at          TEXT,                   -- UTC, when the source answered with it
        eps_pending_since    TEXT,                   -- UTC: waited for since (AC-11)
        eps_misses           INTEGER NOT NULL DEFAULT 0 CHECK (eps_misses >= 0),
                                                     -- days the source answered without it; a
                                                     -- refusal or the limit note is not one
        improved             INTEGER NOT NULL CHECK (improved BETWEEN 0 AND 3),
        figures              TEXT NOT NULL,          -- each figure's sources: JSON, as
                                                     -- candidates.figures
        news                 INTEGER NOT NULL CHECK (news IN (0, 1)),
                                                     -- filed after the selection began, within
                                                     -- report_news_days of first stored; kept,
                                                     -- unless an amendment moves the row
        change               TEXT NOT NULL
            CHECK (change IN ('NEW', 'FIGURES_CAME', 'ESTIMATE_CAME', 'AMENDED', 'SETTLED')),
        shown_at             TEXT NOT NULL,          -- UTC
        PRIMARY KEY (cik, period_end)
    );
    """,
    "CREATE INDEX report_conclusions_shown ON report_conclusions (shown_at);",
    # What Alpha Vantage answered, by ticker and quarter (sad.md §4). A row with no reported figure
    # is asked again; eps_estimate NULL beside a reported figure: the quarter is listed without one.
    """
    CREATE TABLE estimates (
        ticker        TEXT NOT NULL,
        fiscal_end    TEXT NOT NULL,                 -- the source's fiscal period end
        reported_on   TEXT,                          -- the source's reported day
        eps_reported  REAL,
        eps_estimate  REAL,
        read_at       TEXT NOT NULL,                 -- UTC
        PRIMARY KEY (ticker, fiscal_end)
    );
    """,
    # Every request to the estimate's source (PRD N3): at most the settings' 22 a day.
    """
    CREATE TABLE estimate_requests (
        id        INTEGER PRIMARY KEY,
        ticker    TEXT NOT NULL,
        asked_at  TEXT NOT NULL,                     -- UTC
        outcome   TEXT NOT NULL
            CHECK (outcome IN ('ANSWERED', 'NO_QUARTERS', 'REFUSED', 'LIMIT', 'FAILED'))
    );
    """,
    "CREATE INDEX estimate_requests_asked ON estimate_requests (asked_at);",
    # Findings gain REPORT: a conclusion that is news, new or changed (AC-11, AC-13, AC-15).
    """
    CREATE TABLE findings_v4 (
        id            INTEGER PRIMARY KEY,
        selection_id  INTEGER NOT NULL REFERENCES selections(id),
        cik           TEXT NOT NULL,
        kind          TEXT NOT NULL CHECK (kind IN ('WARNING', 'NOTE', 'REPORT')),
        what          TEXT NOT NULL,
        filing_url    TEXT NOT NULL,
        filed         TEXT NOT NULL,
        found_at      TEXT NOT NULL,
        quote         TEXT,
        UNIQUE (selection_id, cik, kind, filing_url, what)
    );
    """,
    """
    INSERT INTO findings_v4
        SELECT id, selection_id, cik, kind, what, filing_url, filed, found_at, quote FROM findings;
    """,
    "DROP TABLE findings;",
    "ALTER TABLE findings_v4 RENAME TO findings;",
)


# A fourth file with its own chain of versions (ADR 0022): the outbox of notifications, the Flags
# delivered and each process's standing with the user and the watcher. The cycle, the collection
# and the selection all write it; the collection and the selection never open state.db (Iter 4
# PRD N7). Contract: docs/modules/dashboard/features/iter7-notifications/data-model.md § `notifications.db`
# version 1, statement for statement; the test holds the two together. The rules a schema cannot
# hold are the store's (data-model.md § Rules the stores keep that a schema cannot; t05).

NOTIFICATIONS_SCHEMA_VERSION = 4

NOTIFICATIONS_V1: tuple[str, ...] = (
    # The migration runner's own table, the shape the other three files have.
    """
    CREATE TABLE schema_version (
        version    INTEGER PRIMARY KEY,
        applied_at TEXT NOT NULL                -- UTC ISO-8601
    );
    """,
    # The outbox: every notification, kept after delivery (about 30 a busy day; KPI 1 reads them).
    # The kinds are a CHECK: each is a message the PRD names, and a new one is a reviewed change.
    """
    CREATE TABLE messages (
        id            INTEGER PRIMARY KEY,      -- the order they are sent in, oldest first
        process       TEXT NOT NULL CHECK (process IN ('cycle', 'collection', 'selection')),
        kind          TEXT NOT NULL CHECK (kind IN (
                          'FLAG',               -- AC-01, AC-04, AC-11's turned Flag
                          'HOLDINGS',           -- AC-12: new and gone, or the empty reading
                          'PRICE_REFUSED',      -- AC-10
                          'MINE_REFUSED', 'TRAIL_CHANGED', -- AC-11
                          'EARNINGS',           -- AC-13
                          'RUN_FAILED', 'RUN_BACK', -- AC-07, AC-08, for any of the three
                          'SELECTION',          -- AC-14
                          'DAY_SUMMARY')),      -- AC-09
        happened_at   TEXT NOT NULL,            -- UTC: the change it reports (AC-03)
        queued_at     TEXT NOT NULL,            -- UTC
        -- As sent, plain text. A cap only: the chat counts UTF-16 units, which SQLite's
        -- length() does not, so the store and the catalogue measure UTF-16 before queueing.
        text          TEXT NOT NULL CHECK (length(text) BETWEEN 1 AND 4096),
        carries       TEXT CHECK (carries IS NULL OR (json_valid(carries)
                          AND kind IN ('FLAG', 'HOLDINGS', 'DAY_SUMMARY'))),
                                                -- JSON {symbol: Flag} this message delivers
        once_key      TEXT UNIQUE,              -- for what is told once: 'EARNINGS NUKO
                                                -- 2026-11-19', 'MINE NUKO 80 not a percent';
                                                -- NULL for the rest
        delivered_at  TEXT,                     -- UTC; NULL until the service confirms it
        attempts      INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
        last_error    TEXT                      -- the last refusal, redacted (§8 of sad.md)
        -- No CHECK that delivered_at follows queued_at: a clock stepped back between the two would
        -- refuse the write after the message went out, and the message would be sent again.
    );
    """,
    # What waits, oldest first: the send at the end of every run reads only these rows.
    """
    CREATE INDEX messages_waiting ON messages (id) WHERE delivered_at IS NULL;
    """,
    # The Flag last delivered for each holding: what a change is judged against (AC-02).
    """
    CREATE TABLE flags_delivered (
        account_id    TEXT NOT NULL,
        symbol        TEXT NOT NULL,
        flag          TEXT NOT NULL CHECK (flag IN ('OK', 'WATCH', 'STOP TRIGGERED', 'NEW')),
        delivered_at  TEXT NOT NULL,            -- UTC
        message_id    INTEGER NOT NULL REFERENCES messages(id),
        watch_told_on TEXT,                     -- New York date WATCH was last told (AC-18)
        PRIMARY KEY (account_id, symbol)
    );
    """,
    # Each process's standing with the user and the watcher.
    """
    CREATE TABLE processes (
        process       TEXT PRIMARY KEY CHECK (process IN ('cycle', 'collection', 'selection')),
        failing_since TEXT,                     -- UTC of the first failed run told; NULL when well
        failed_runs   INTEGER NOT NULL DEFAULT 0 CHECK (failed_runs >= 0), -- since then (AC-07)
        check_uuid    TEXT,                     -- the watcher's id for its check, looked up once
        reported_at   TEXT,                     -- UTC of the last report
        deadline      TEXT,                     -- UTC the last report set (AC-06)
        CHECK ((failing_since IS NULL) = (failed_runs = 0))
    );
    """,
)

# Iter 7 t14, the review of PR #134. Contract: data-model.md § `notifications.db` version 2. A
# message the chat refuses for good holds every later one (t11); `make unblock-message` sets it
# aside by hand: kept, with its once-only key, so it is never queued again, but never sent and its
# `carries` never applied — a change it told is judged again and told afresh. Never a delivered one.
NOTIFICATIONS_V2: tuple[str, ...] = (
    """
    ALTER TABLE messages ADD COLUMN set_aside_at TEXT
        CHECK (set_aside_at IS NULL OR delivered_at IS NULL);
    """,
    """
    ALTER TABLE messages ADD COLUMN set_aside_why TEXT
        CHECK ((set_aside_why IS NULL) = (set_aside_at IS NULL)
               AND (set_aside_why IS NULL OR length(set_aside_why) > 0));
    """,
)

# The owner, 2026-10-26 (AC-07 amended). Contract: data-model.md § `notifications.db` version 3.
# Within a failing streak only the first failure was told; now a failure of a class the streak has
# not told yet is told too, once. The classes told are kept with the standing, a sorted JSON array,
# exactly while the process fails. SQLite checks a new column's CHECK against the rows already there
# and adds no table CHECK to a table, so the table is rebuilt: a streak kept by version 2 — none was
# ever released — takes an empty set, and its next failure is told.
NOTIFICATIONS_V3: tuple[str, ...] = (
    """
    CREATE TABLE processes_v3 (
        process       TEXT PRIMARY KEY CHECK (process IN ('cycle', 'collection', 'selection')),
        failing_since TEXT,
        failed_runs   INTEGER NOT NULL DEFAULT 0 CHECK (failed_runs >= 0),
        failing_kinds TEXT CHECK (failing_kinds IS NULL
                                  OR (json_valid(failing_kinds)
                                      AND json_type(failing_kinds) = 'array')),
        check_uuid    TEXT,
        reported_at   TEXT,
        deadline      TEXT,
        CHECK ((failing_since IS NULL) = (failed_runs = 0)),
        CHECK ((failing_since IS NULL) = (failing_kinds IS NULL))
    );
    """,
    """
    INSERT INTO processes_v3 (process, failing_since, failed_runs, failing_kinds, check_uuid,
                              reported_at, deadline)
    SELECT process, failing_since, failed_runs,
           CASE WHEN failing_since IS NULL THEN NULL ELSE '[]' END,
           check_uuid, reported_at, deadline
    FROM processes;
    """,
    """
    DROP TABLE processes;
    """,
    """
    ALTER TABLE processes_v3 RENAME TO processes;
    """,
)


# Post-sale watch, t01. Contract: docs/modules/stops/features/post-sale-watch/data-model.md § notifications.db
# version 4. Two more kinds of message, REENTRY and SOLD_WATCH; SQLite cannot widen a CHECK, so
# `messages` is rebuilt, and `flags_delivered` with it: dropping a table that rows still point at
# fails at the commit even with the check deferred, so the copy of the child points at the copy of
# the parent, the old child goes before the old parent, and renaming the parent's copy rewrites the
# child copy's reference. Every column, CHECK, row and id keeps its version-3 shape.
NOTIFICATIONS_V4: tuple[str, ...] = (
    """
    CREATE TABLE messages_v4 (
        id            INTEGER PRIMARY KEY,
        process       TEXT NOT NULL CHECK (process IN ('cycle', 'collection', 'selection')),
        kind          TEXT NOT NULL CHECK (kind IN (
                          'FLAG', 'HOLDINGS', 'PRICE_REFUSED', 'MINE_REFUSED', 'TRAIL_CHANGED',
                          'EARNINGS', 'RUN_FAILED', 'RUN_BACK', 'SELECTION', 'DAY_SUMMARY',
                          'REENTRY',            -- post-sale watch AC-02 - AC-04
                          'SOLD_WATCH')),       -- post-sale watch AC-01, AC-07b, AC-08, AC-13
        happened_at   TEXT NOT NULL,
        queued_at     TEXT NOT NULL,
        text          TEXT NOT NULL CHECK (length(text) BETWEEN 1 AND 4096),
        carries       TEXT CHECK (carries IS NULL OR (json_valid(carries)
                          AND kind IN ('FLAG', 'HOLDINGS', 'DAY_SUMMARY'))),
        once_key      TEXT UNIQUE,
        delivered_at  TEXT,
        attempts      INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
        last_error    TEXT,
        set_aside_at  TEXT CHECK (set_aside_at IS NULL OR delivered_at IS NULL),
        set_aside_why TEXT CHECK ((set_aside_why IS NULL) = (set_aside_at IS NULL)
                                  AND (set_aside_why IS NULL OR length(set_aside_why) > 0))
    );
    """,
    """
    INSERT INTO messages_v4 (id, process, kind, happened_at, queued_at, text, carries, once_key,
                             delivered_at, attempts, last_error, set_aside_at, set_aside_why)
    SELECT id, process, kind, happened_at, queued_at, text, carries, once_key,
           delivered_at, attempts, last_error, set_aside_at, set_aside_why
    FROM messages;
    """,
    """
    CREATE TABLE flags_delivered_v4 (
        account_id    TEXT NOT NULL,
        symbol        TEXT NOT NULL,
        flag          TEXT NOT NULL CHECK (flag IN ('OK', 'WATCH', 'STOP TRIGGERED', 'NEW')),
        delivered_at  TEXT NOT NULL,
        message_id    INTEGER NOT NULL REFERENCES messages_v4(id),
        watch_told_on TEXT,
        PRIMARY KEY (account_id, symbol)
    );
    """,
    """
    INSERT INTO flags_delivered_v4 (account_id, symbol, flag, delivered_at, message_id,
                                    watch_told_on)
    SELECT account_id, symbol, flag, delivered_at, message_id, watch_told_on
    FROM flags_delivered;
    """,
    """
    DROP TABLE flags_delivered;
    """,
    """
    DROP TABLE messages;
    """,
    """
    ALTER TABLE messages_v4 RENAME TO messages;
    """,
    """
    ALTER TABLE flags_delivered_v4 RENAME TO flags_delivered;
    """,
    """
    CREATE INDEX messages_waiting ON messages (id) WHERE delivered_at IS NULL;
    """,
)
