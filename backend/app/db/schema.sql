-- Symbol Page MVP: Database Schema
-- All tables use ON CONFLICT for safe concurrent access.

-- =====================================================
-- SYMBOLS (Universe of NYSE/NASDAQ tickers)
-- =====================================================
CREATE TABLE IF NOT EXISTS symbols (
    symbol VARCHAR(20) PRIMARY KEY,
    name VARCHAR(255),
    exchange VARCHAR(20),
    type VARCHAR(20) DEFAULT 'stock',
    is_active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_symbols_exchange ON symbols(exchange);
CREATE INDEX IF NOT EXISTS idx_symbols_active ON symbols(is_active);

-- =====================================================
-- COMPANIES (Profile data from FMP)
-- =====================================================
CREATE TABLE IF NOT EXISTS companies (
    symbol VARCHAR(20) PRIMARY KEY,
    name VARCHAR(255),
    exchange VARCHAR(20),
    sector VARCHAR(100),
    industry VARCHAR(200),
    currency VARCHAR(10) DEFAULT 'USD',
    description TEXT,
    market_cap BIGINT,
    rating VARCHAR(10) CHECK (rating IN ('good', 'bad')),
    note TEXT,
    last_updated TIMESTAMPTZ DEFAULT NOW()
);

-- Ensure new columns exist on older databases
ALTER TABLE companies
  ADD COLUMN IF NOT EXISTS rating VARCHAR(10) CHECK (rating IN ('good', 'bad'));
ALTER TABLE companies
  ADD COLUMN IF NOT EXISTS note TEXT;

CREATE INDEX IF NOT EXISTS idx_companies_sector ON companies(sector);
CREATE INDEX IF NOT EXISTS idx_companies_industry ON companies(industry);
CREATE INDEX IF NOT EXISTS idx_companies_rating ON companies(rating);

-- =====================================================
-- QUARTERLY INCOME STATEMENTS
-- =====================================================
CREATE TABLE IF NOT EXISTS quarterly_income (
    symbol VARCHAR(20) NOT NULL,
    period_end_date DATE NOT NULL,
    fiscal_year INTEGER,
    fiscal_quarter INTEGER,
    filing_date DATE,
    revenue BIGINT,
    cost_of_revenue BIGINT,
    gross_profit BIGINT,
    operating_income BIGINT,
    income_before_tax BIGINT,
    income_tax_expense BIGINT,
    net_income BIGINT,
    eps_basic NUMERIC(12,4),
    eps_diluted NUMERIC(12,4),
    weighted_avg_shares_diluted BIGINT,
    ebitda BIGINT,
    interest_expense BIGINT,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),

    PRIMARY KEY (symbol, period_end_date)
);

CREATE INDEX IF NOT EXISTS idx_qi_symbol ON quarterly_income(symbol);
CREATE INDEX IF NOT EXISTS idx_qi_fiscal_year ON quarterly_income(symbol, fiscal_year);

-- =====================================================
-- QUARTERLY BALANCE SHEETS
-- =====================================================
CREATE TABLE IF NOT EXISTS quarterly_balance_sheet (
    symbol VARCHAR(20) NOT NULL,
    period_end_date DATE NOT NULL,
    fiscal_year INTEGER,
    fiscal_quarter INTEGER,
    filing_date DATE,
    total_assets BIGINT,
    total_liabilities BIGINT,
    total_equity BIGINT,
    cash_and_equivalents BIGINT,
    short_term_investments BIGINT,
    total_current_assets BIGINT,
    total_current_liabilities BIGINT,
    long_term_debt BIGINT,
    short_term_debt BIGINT,
    goodwill BIGINT,
    intangible_assets BIGINT,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),

    PRIMARY KEY (symbol, period_end_date)
);

CREATE INDEX IF NOT EXISTS idx_qbs_symbol ON quarterly_balance_sheet(symbol);
CREATE INDEX IF NOT EXISTS idx_qbs_fiscal_year ON quarterly_balance_sheet(symbol, fiscal_year);

-- =====================================================
-- QUARTERLY CASH FLOW STATEMENTS
-- =====================================================
CREATE TABLE IF NOT EXISTS quarterly_cash_flow (
    symbol VARCHAR(20) NOT NULL,
    period_end_date DATE NOT NULL,
    fiscal_year INTEGER,
    fiscal_quarter INTEGER,
    filing_date DATE,
    net_cash_operating BIGINT,
    capex BIGINT,
    free_cash_flow BIGINT,
    dividends_paid BIGINT,
    common_stock_repurchased BIGINT,
    depreciation_amortization BIGINT,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),

    PRIMARY KEY (symbol, period_end_date)
);

CREATE INDEX IF NOT EXISTS idx_qcf_symbol ON quarterly_cash_flow(symbol);
CREATE INDEX IF NOT EXISTS idx_qcf_fiscal_year ON quarterly_cash_flow(symbol, fiscal_year);

-- =====================================================
-- SAVED SCREENS (named screener filter presets)
-- =====================================================
CREATE TABLE IF NOT EXISTS saved_screens (
    id SERIAL PRIMARY KEY,
    name VARCHAR(255) NOT NULL,
    filters JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- =====================================================
-- INGESTION STATE (for resumable bulk jobs)
-- =====================================================
CREATE TABLE IF NOT EXISTS ingestion_state (
    symbol VARCHAR(20) NOT NULL,
    job_type VARCHAR(30) NOT NULL,  -- 'fundamentals', 'profile'
    status VARCHAR(20) NOT NULL DEFAULT 'pending',  -- 'pending', 'complete', 'error'
    last_updated TIMESTAMPTZ DEFAULT NOW(),
    error_message TEXT,

    PRIMARY KEY (symbol, job_type)
);

CREATE INDEX IF NOT EXISTS idx_ingestion_status ON ingestion_state(job_type, status);

-- =====================================================
-- TOURNAMENTS (single active)
-- =====================================================
CREATE TABLE IF NOT EXISTS tournaments (
    id SERIAL PRIMARY KEY,
    status VARCHAR(20) NOT NULL DEFAULT 'active', -- active | complete | abandoned
    seed_formula VARCHAR(200) NOT NULL,
    total_stocks INTEGER NOT NULL,
    bracket_size INTEGER NOT NULL,
    total_rounds INTEGER NOT NULL,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_tournaments_active
  ON tournaments(status)
  WHERE status = 'active';

CREATE TABLE IF NOT EXISTS tournament_entries (
    tournament_id INTEGER NOT NULL REFERENCES tournaments(id) ON DELETE CASCADE,
    symbol VARCHAR(20) NOT NULL,
    seed_rank INTEGER NOT NULL,
    seed_score NUMERIC(18,6) NOT NULL,
    PRIMARY KEY (tournament_id, symbol)
);

CREATE INDEX IF NOT EXISTS idx_tournament_entries_rank
  ON tournament_entries(tournament_id, seed_rank);

CREATE TABLE IF NOT EXISTS tournament_matches (
    id SERIAL PRIMARY KEY,
    tournament_id INTEGER NOT NULL REFERENCES tournaments(id) ON DELETE CASCADE,
    round INTEGER NOT NULL,
    match_index INTEGER NOT NULL,
    symbol_a VARCHAR(20),
    symbol_b VARCHAR(20),
    winner_symbol VARCHAR(20),
    decided_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE (tournament_id, round, match_index)
);

CREATE INDEX IF NOT EXISTS idx_tournament_matches_round
  ON tournament_matches(tournament_id, round, match_index);

CREATE TABLE IF NOT EXISTS tournament_results (
    tournament_id INTEGER NOT NULL REFERENCES tournaments(id) ON DELETE CASCADE,
    symbol VARCHAR(20) NOT NULL,
    rank INTEGER NOT NULL,
    PRIMARY KEY (tournament_id, symbol)
);

-- =====================================================
-- DAILY PRICES (historical adjusted close from FMP)
-- =====================================================
CREATE TABLE IF NOT EXISTS daily_prices (
    symbol VARCHAR(20) NOT NULL,
    price_date DATE NOT NULL,
    adj_close NUMERIC(12,4) NOT NULL,
    PRIMARY KEY (symbol, price_date)
);

CREATE INDEX IF NOT EXISTS idx_dp_symbol ON daily_prices(symbol);
CREATE INDEX IF NOT EXISTS idx_dp_date ON daily_prices(price_date);

-- =====================================================
-- BACKTEST RUNS (metadata per execution)
-- =====================================================
CREATE TABLE IF NOT EXISTS backtest_runs (
    id SERIAL PRIMARY KEY,
    run_date TIMESTAMPTZ DEFAULT NOW(),
    params JSONB NOT NULL DEFAULT '{}',
    status VARCHAR(20) NOT NULL DEFAULT 'running',
    symbol_count INTEGER,
    observation_count INTEGER,
    error_message TEXT
);

-- =====================================================
-- BACKTEST OBSERVATIONS (one row per stock per eval date)
-- =====================================================
CREATE TABLE IF NOT EXISTS backtest_observations (
    id BIGSERIAL PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES backtest_runs(id) ON DELETE CASCADE,
    symbol VARCHAR(20) NOT NULL,
    eval_date DATE NOT NULL,
    close_price NUMERIC(12,4),

    ev_ebit NUMERIC(12,4),
    price_gross_profit NUMERIC(12,4),
    price_sales NUMERIC(12,4),

    ev_ebit_zscore NUMERIC(8,4),
    price_gross_profit_zscore NUMERIC(8,4),
    price_sales_zscore NUMERIC(8,4),

    price_zscore NUMERIC(8,4),
    price_percentile NUMERIC(8,4),

    rsi_14 NUMERIC(8,4),
    drawdown_from_ath NUMERIC(8,4),
    price_vs_200d_ma NUMERIC(8,4),
    momentum_63d NUMERIC(8,4),
    momentum_126d NUMERIC(8,4),

    forward_return NUMERIC(8,4),

    UNIQUE (run_id, symbol, eval_date)
);

CREATE INDEX IF NOT EXISTS idx_bo_run ON backtest_observations(run_id);

-- =====================================================
-- BACKTEST QUINTILES (pre-aggregated signal results)
-- =====================================================
CREATE TABLE IF NOT EXISTS backtest_quintiles (
    id BIGSERIAL PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES backtest_runs(id) ON DELETE CASCADE,
    signal_name VARCHAR(40) NOT NULL,
    quintile INTEGER NOT NULL CHECK (quintile BETWEEN 1 AND 10),
    observation_count INTEGER NOT NULL,
    mean_forward_return NUMERIC(8,4),
    median_forward_return NUMERIC(8,4),
    min_signal_value NUMERIC(12,4),
    max_signal_value NUMERIC(12,4),

    UNIQUE (run_id, signal_name, quintile)
);

CREATE INDEX IF NOT EXISTS idx_bq_run ON backtest_quintiles(run_id);
