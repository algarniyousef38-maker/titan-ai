-- TITAN AI - PostgreSQL schema v1 (Phase 2)
-- Principles:
--   * Append-only event tables for orders, risk decisions and audit.
--   * Every market datum carries source + provider timestamp + ingest time.
--   * Paper and live are separated by an environment column with a CHECK,
--     and every execution record carries `simulated`.
--   * Strategies are versioned; live runs reference an immutable version.

BEGIN;

CREATE SCHEMA IF NOT EXISTS titan;
SET search_path = titan;

CREATE TYPE environment AS ENUM ('paper', 'live');
CREATE TYPE market AS ENUM ('saudi_equity','us_equity','us_options','crypto_spot','crypto_usdm_futures','fx');
CREATE TYPE side AS ENUM ('buy','sell');
CREATE TYPE intent AS ENUM ('open','reduce');
CREATE TYPE order_status AS ENUM ('pending_risk','risk_rejected','pending_submit','unknown','submitted','partially_filled','filled','cancelled','rejected');

-- ---------------------------------------------------------------- reference
CREATE TABLE data_source (
    id              SERIAL PRIMARY KEY,
    name            TEXT UNIQUE NOT NULL,           -- 'ibkr','binance','sahmk', ...
    kind            TEXT NOT NULL CHECK (kind IN ('market_data','broker','fundamentals','news','economic','onchain','fx')),
    official_docs   TEXT,
    license_notes   TEXT,
    realtime        BOOLEAN,                         -- NULL = not yet verified
    verified_at     TIMESTAMPTZ
);

CREATE TABLE instrument (
    id              BIGSERIAL PRIMARY KEY,
    symbol          TEXT NOT NULL,
    market          market NOT NULL,
    currency        TEXT NOT NULL,
    multiplier      NUMERIC(20,8) NOT NULL DEFAULT 1,
    option_right    TEXT CHECK (option_right IN ('call','put')),
    strike          NUMERIC(20,8),
    expiry          DATE,
    underlying_id   BIGINT REFERENCES instrument(id),
    listed_from     DATE,                            -- survivorship: keep delisted names
    delisted_on     DATE,
    meta            JSONB NOT NULL DEFAULT '{}',
    UNIQUE NULLS NOT DISTINCT (symbol, market, expiry, strike, option_right),
    CHECK (delisted_on IS NULL OR listed_from IS NULL OR delisted_on >= listed_from),
    CHECK ((market = 'us_options') = (option_right IS NOT NULL AND strike IS NOT NULL AND expiry IS NOT NULL))
);

CREATE TABLE symbol_history (                         -- ticker changes, mergers
    instrument_id   BIGINT NOT NULL REFERENCES instrument(id),
    symbol          TEXT NOT NULL,
    valid_from      DATE NOT NULL,
    valid_to        DATE,
    PRIMARY KEY (instrument_id, valid_from)
);

CREATE TABLE corporate_action (
    id              BIGSERIAL PRIMARY KEY,
    instrument_id   BIGINT NOT NULL REFERENCES instrument(id),
    type            TEXT NOT NULL CHECK (type IN ('split','reverse_split','cash_dividend','stock_dividend','rights_issue','merger','spinoff','delisting','symbol_change')),
    ex_date         DATE,
    ratio           NUMERIC(20,10),
    amount          NUMERIC(20,10),
    currency        TEXT,
    announced_at    TIMESTAMPTZ,                     -- when it became public
    ingested_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    source_id       INT
);

CREATE TABLE trading_calendar (
    market          market NOT NULL,
    local_date      DATE NOT NULL,
    is_closed       BOOLEAN NOT NULL,
    open_local      TIME,
    close_local     TIME,
    source_url      TEXT NOT NULL,
    verified_at     TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (market, local_date)
);

-- ------------------------------------------------------------- market data
CREATE TABLE bar (
    instrument_id   BIGINT NOT NULL REFERENCES instrument(id),
    interval        TEXT NOT NULL,                   -- '1m','1d', ...
    ts              TIMESTAMPTZ NOT NULL,            -- bar open, provider time
    open            NUMERIC(24,10) NOT NULL,
    high            NUMERIC(24,10) NOT NULL,
    low             NUMERIC(24,10) NOT NULL,
    close           NUMERIC(24,10) NOT NULL,
    volume          NUMERIC(28,10) NOT NULL,
    source_id       INT NOT NULL REFERENCES data_source(id),
    ingested_at     TIMESTAMPTZ NOT NULL DEFAULT now(),  -- point-in-time: what we knew when
    -- Raw (unadjusted) prices only; adjustments are derived from corporate_action.
    -- Corrections insert a new row; backtests read WHERE ingested_at <= :asof.
    PRIMARY KEY (instrument_id, interval, ts, source_id, ingested_at)
);

CREATE TABLE option_quote (
    instrument_id   BIGINT NOT NULL REFERENCES instrument(id),   -- the contract
    provider_ts     TIMESTAMPTZ NOT NULL,
    bid NUMERIC(20,6), ask NUMERIC(20,6), bid_size NUMERIC(20,4), ask_size NUMERIC(20,4),
    last NUMERIC(20,6), volume NUMERIC(20,4), open_interest NUMERIC(20,4),
    iv NUMERIC(12,8), delta NUMERIC(12,8), gamma NUMERIC(12,8), theta NUMERIC(12,8), vega NUMERIC(12,8), rho NUMERIC(12,8),
    underlying_px   NUMERIC(20,6),
    greeks_source   TEXT NOT NULL CHECK (greeks_source IN ('provider','computed')),
    source_id       INT NOT NULL REFERENCES data_source(id),
    ingested_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (instrument_id, provider_ts, source_id)
);

CREATE TABLE fundamental_fact (
    id              BIGSERIAL PRIMARY KEY,
    instrument_id   BIGINT NOT NULL REFERENCES instrument(id),
    metric          TEXT NOT NULL,                   -- revenue, ebitda, fcf, total_debt ...
    period_end      DATE NOT NULL,
    period_type     TEXT NOT NULL CHECK (period_type IN ('Q','H','FY','TTM')),
    value           NUMERIC(28,6) NOT NULL,
    currency        TEXT NOT NULL,
    filed_at        TIMESTAMPTZ NOT NULL,            -- public availability time (no look-ahead)
    restates_id     BIGINT REFERENCES fundamental_fact(id),
    source_url      TEXT NOT NULL,
    ingested_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE macro_release (
    series          TEXT NOT NULL,                   -- e.g. 'US.CPI.YoY', 'SA.SAMA.repo'
    period          DATE NOT NULL,
    value           NUMERIC(20,8) NOT NULL,
    release_ts      TIMESTAMPTZ NOT NULL,
    vintage         SMALLINT NOT NULL DEFAULT 1,     -- revisions get a new vintage
    consensus       NUMERIC(20,8),
    source_url      TEXT NOT NULL,
    PRIMARY KEY (series, period, vintage)
);

CREATE TABLE quote_snapshot (
    id              BIGSERIAL PRIMARY KEY,
    instrument_id   BIGINT NOT NULL REFERENCES instrument(id),
    bid             NUMERIC(24,10), ask NUMERIC(24,10), last NUMERIC(24,10),
    bid_size        NUMERIC(24,10), ask_size NUMERIC(24,10),
    provider_ts     TIMESTAMPTZ NOT NULL,
    is_delayed      BOOLEAN NOT NULL,
    source_id       INT NOT NULL REFERENCES data_source(id),
    ingested_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE data_quality_issue (
    id              BIGSERIAL PRIMARY KEY,
    instrument_id   BIGINT REFERENCES instrument(id),
    source_id       INT REFERENCES data_source(id),
    kind            TEXT NOT NULL,                   -- missing, delayed, stale, outlier, inconsistent
    detail          JSONB NOT NULL,
    detected_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at     TIMESTAMPTZ
);

-- ---------------------------------------------------- research & strategies
CREATE TABLE strategy (
    id              SERIAL PRIMARY KEY,
    name            TEXT UNIQUE NOT NULL,
    description     TEXT
);

CREATE TABLE strategy_version (
    id              SERIAL PRIMARY KEY,
    strategy_id     INT NOT NULL REFERENCES strategy(id),
    version         TEXT NOT NULL,
    code_hash       TEXT NOT NULL,                   -- git sha of the implementation
    params          JSONB NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('research','backtested','paper','approved_live','retired')),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (strategy_id, version)
);
-- Versions are immutable once past 'research'.
CREATE FUNCTION forbid_version_param_change() RETURNS trigger AS $$
BEGIN
    IF OLD.status <> 'research' AND NEW.status = 'research' THEN
        RAISE EXCEPTION 'strategy_version % cannot return to research', OLD.id;
    END IF;
    IF OLD.status <> 'research' AND (NEW.params IS DISTINCT FROM OLD.params OR NEW.code_hash IS DISTINCT FROM OLD.code_hash) THEN
        RAISE EXCEPTION 'strategy_version % is frozen; create a new version', OLD.id;
    END IF;
    RETURN NEW;
END $$ LANGUAGE plpgsql;
CREATE TRIGGER strategy_version_frozen BEFORE UPDATE ON strategy_version
    FOR EACH ROW EXECUTE FUNCTION forbid_version_param_change();

CREATE TABLE backtest_run (
    id              BIGSERIAL PRIMARY KEY,
    strategy_version_id INT NOT NULL REFERENCES strategy_version(id),
    method          TEXT NOT NULL CHECK (method IN ('in_sample','walk_forward','out_of_sample','stress','monte_carlo')),
    period_start    DATE NOT NULL,
    period_end      DATE NOT NULL,
    cost_model      JSONB NOT NULL,                  -- fees, spread, slippage, fixed monthly costs
    data_asof       TIMESTAMPTZ NOT NULL,            -- point-in-time cut for all inputs
    universe        JSONB NOT NULL,                  -- definition incl. delisted names
    dataset_hash    TEXT NOT NULL,
    code_hash       TEXT NOT NULL,
    seed            BIGINT,
    trial_count     INT NOT NULL DEFAULT 1,          -- for multiple-testing correction
    parent_search_id BIGINT,                         -- parameter-search lineage
    metrics         JSONB NOT NULL,
    benchmark       TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE backtest_trade (
    backtest_id     BIGINT NOT NULL REFERENCES backtest_run(id),
    seq             INT NOT NULL,
    instrument_id   BIGINT NOT NULL REFERENCES instrument(id),
    side            side NOT NULL,
    quantity        NUMERIC(24,10) NOT NULL,
    entry_ts        TIMESTAMPTZ NOT NULL, entry_px NUMERIC(24,10) NOT NULL,
    exit_ts         TIMESTAMPTZ, exit_px NUMERIC(24,10),
    costs           NUMERIC(24,10) NOT NULL,
    PRIMARY KEY (backtest_id, seq)
);

CREATE TABLE backtest_equity (
    backtest_id     BIGINT NOT NULL REFERENCES backtest_run(id),
    ts              TIMESTAMPTZ NOT NULL,
    equity          NUMERIC(24,10) NOT NULL,
    PRIMARY KEY (backtest_id, ts)
);

CREATE TABLE research_thesis (
    id              BIGSERIAL PRIMARY KEY,
    instrument_id   BIGINT REFERENCES instrument(id),
    author_agent    TEXT NOT NULL,
    title           TEXT NOT NULL,
    facts           JSONB NOT NULL,                  -- [{claim, source_url, source_ts}]
    interpretations JSONB NOT NULL,
    conflicting_evidence JSONB NOT NULL DEFAULT '[]',
    base_case       TEXT, bull_case TEXT, bear_case TEXT,
    expected_value  NUMERIC,
    uncertainty     JSONB,
    benchmark       TEXT,
    invalidation    TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','rejected','acted_on','invalidated','closed')),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE thesis_review (                          -- five anonymous reviewers
    id              BIGSERIAL PRIMARY KEY,
    thesis_id       BIGINT NOT NULL REFERENCES research_thesis(id),
    reviewer_slot   SMALLINT NOT NULL CHECK (reviewer_slot BETWEEN 1 AND 5),
    verdict         TEXT NOT NULL CHECK (verdict IN ('support','oppose','insufficient_evidence')),
    reasoning       TEXT NOT NULL,
    reasoning_quality NUMERIC CHECK (reasoning_quality BETWEEN 0 AND 1),  -- scored by supervisor
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (thesis_id, reviewer_slot)
);

CREATE TABLE decision_record (                        -- architecture & investment decisions
    id              BIGSERIAL PRIMARY KEY,
    kind            TEXT NOT NULL CHECK (kind IN ('architecture','investment','risk','model_change')),
    subject         TEXT NOT NULL,
    decision        TEXT NOT NULL,
    rationale       TEXT NOT NULL,
    reviews         JSONB NOT NULL DEFAULT '[]',
    decided_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE market_regime (
    market          market NOT NULL,
    ts              TIMESTAMPTZ NOT NULL,
    regime          TEXT NOT NULL,
    model_version   TEXT NOT NULL,
    computed_at     TIMESTAMPTZ NOT NULL DEFAULT now(),   -- information time
    features        JSONB,
    PRIMARY KEY (market, ts, model_version)
);

-- ------------------------------------------------------- accounts & orders
CREATE TABLE account (
    id              TEXT PRIMARY KEY,
    broker          TEXT NOT NULL,
    environment     environment NOT NULL,
    base_currency   TEXT NOT NULL,
    allocation_sar  NUMERIC(20,4) NOT NULL CHECK (allocation_sar >= 0),
    is_options_allocation BOOLEAN NOT NULL DEFAULT FALSE,
    live_enabled    BOOLEAN NOT NULL DEFAULT FALSE,
    CHECK (NOT is_options_allocation OR allocation_sar <= 100),          -- hard cap
    CHECK (environment = 'live' OR live_enabled = FALSE)
);

-- Total allocation hard cap (5,000 SAR planning capital)
CREATE FUNCTION check_total_allocation() RETURNS trigger AS $$
BEGIN
    IF (SELECT COALESCE(SUM(allocation_sar),0) FROM titan.account) > 5000 THEN
        RAISE EXCEPTION 'total allocation exceeds 5000 SAR planning capital';
    END IF;
    RETURN NULL;
END $$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER account_total_allocation AFTER INSERT OR UPDATE ON account
    DEFERRABLE INITIALLY IMMEDIATE FOR EACH ROW EXECUTE FUNCTION check_total_allocation();

CREATE TABLE order_request (
    client_order_id TEXT PRIMARY KEY,                -- duplicate protection at DB level too
    account_id      TEXT NOT NULL REFERENCES account(id),
    environment     environment NOT NULL,
    instrument_id   BIGINT NOT NULL REFERENCES instrument(id),
    side            side NOT NULL,
    intent          intent NOT NULL,
    quantity        NUMERIC(24,10) NOT NULL CHECK (quantity > 0),
    order_type      TEXT NOT NULL,
    limit_price     NUMERIC(24,10),
    stop_price      NUMERIC(24,10),
    protective_stop NUMERIC(24,10),
    leverage        NUMERIC(10,4) NOT NULL DEFAULT 1,
    strategy_version_id INT REFERENCES strategy_version(id),
    thesis_id       BIGINT REFERENCES research_thesis(id),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE risk_decision (
    id              BIGSERIAL PRIMARY KEY,
    client_order_id TEXT NOT NULL REFERENCES order_request(client_order_id),
    approved        BOOLEAN NOT NULL,
    reasons         TEXT[] NOT NULL,
    checks_passed   TEXT[] NOT NULL,
    engine_version  TEXT NOT NULL,
    decided_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE order_event (                            -- append-only
    id              BIGSERIAL PRIMARY KEY,
    client_order_id TEXT NOT NULL REFERENCES order_request(client_order_id),
    broker_order_id TEXT,
    status          order_status NOT NULL,
    filled_qty      NUMERIC(24,10) NOT NULL DEFAULT 0,
    avg_fill_price  NUMERIC(24,10),
    fees            NUMERIC(24,10),
    environment     environment NOT NULL,
    simulated       BOOLEAN NOT NULL,
    raw             JSONB NOT NULL DEFAULT '{}',
    event_ts        TIMESTAMPTZ NOT NULL,
    CHECK (environment = 'live' OR simulated = TRUE)      -- paper is always simulated
);

CREATE TABLE position_snapshot (
    account_id      TEXT NOT NULL REFERENCES account(id),
    instrument_id   BIGINT NOT NULL REFERENCES instrument(id),
    quantity        NUMERIC(24,10) NOT NULL,
    avg_price       NUMERIC(24,10) NOT NULL,
    mark_price      NUMERIC(24,10),
    source          TEXT NOT NULL,                   -- 'broker' or 'internal'
    as_of           TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (account_id, instrument_id, source, as_of)
);

CREATE TABLE reconciliation_run (
    id              BIGSERIAL PRIMARY KEY,
    account_id      TEXT NOT NULL REFERENCES account(id),
    ok              BOOLEAN NOT NULL,
    differences     JSONB NOT NULL DEFAULT '[]',
    ran_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Persisted kill switch. Startup is fail-closed: if this row is missing or
-- unreadable the engine starts with the kill switch ENGAGED.
CREATE TABLE kill_switch_state (
    id              BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (id),   -- single row
    engaged         BOOLEAN NOT NULL,
    reason          TEXT,
    changed_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    changed_by      TEXT NOT NULL                    -- 'risk_engine' or 'owner'
);

CREATE TABLE equity_mark (
    account_id      TEXT NOT NULL REFERENCES account(id),
    as_of           TIMESTAMPTZ NOT NULL,
    equity_sar      NUMERIC(20,4) NOT NULL,
    day_start_sar   NUMERIC(20,4) NOT NULL,
    peak_sar        NUMERIC(20,4) NOT NULL,
    PRIMARY KEY (account_id, as_of)
);

CREATE TABLE risk_event (
    id              BIGSERIAL PRIMARY KEY,
    account_id      TEXT REFERENCES account(id),
    kind            TEXT NOT NULL,                   -- daily_loss, drawdown, kill_switch, connectivity...
    detail          JSONB NOT NULL,
    occurred_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE trade_journal (
    id              BIGSERIAL PRIMARY KEY,
    account_id      TEXT NOT NULL REFERENCES account(id),
    instrument_id   BIGINT NOT NULL REFERENCES instrument(id),
    environment     environment NOT NULL,
    opened_at       TIMESTAMPTZ NOT NULL,
    closed_at       TIMESTAMPTZ,
    realized_pnl_sar NUMERIC(20,4),
    thesis_id       BIGINT REFERENCES research_thesis(id),
    entry_reason    TEXT NOT NULL,
    exit_reason     TEXT,
    post_trade_review TEXT,
    lessons         TEXT
);

-- ------------------------------------------------------- agents & audit
CREATE TABLE agent_activity (
    id              BIGSERIAL PRIMARY KEY,
    agent           TEXT NOT NULL,
    action          TEXT NOT NULL,
    input_ref       TEXT,
    output          JSONB,
    started_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at     TIMESTAMPTZ
);

CREATE TABLE audit_log (                              -- append-only; no secrets
    id              BIGSERIAL PRIMARY KEY,
    kind            TEXT NOT NULL,
    payload         JSONB NOT NULL,
    at              TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE FUNCTION forbid_mutation() RETURNS trigger AS $$
BEGIN RAISE EXCEPTION '% is append-only', TG_TABLE_NAME; END $$ LANGUAGE plpgsql;
CREATE TRIGGER audit_log_append_only BEFORE UPDATE OR DELETE ON audit_log FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
CREATE TRIGGER order_event_append_only BEFORE UPDATE OR DELETE ON order_event FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
CREATE TRIGGER risk_decision_append_only BEFORE UPDATE OR DELETE ON risk_decision FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

CREATE TABLE notification_log (
    id              BIGSERIAL PRIMARY KEY,
    kind            TEXT NOT NULL,
    channel         TEXT NOT NULL,
    simulated       BOOLEAN NOT NULL,
    title           TEXT NOT NULL,
    sent_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    delivered       BOOLEAN
);

COMMIT;
