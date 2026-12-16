-- 第一阶段事实层 schema（DuckDB）
-- 口径说明见 docs/技术方案.md 第 3 节

CREATE TABLE IF NOT EXISTS stock_daily (
    stock_code      VARCHAR NOT NULL,
    trade_date      DATE    NOT NULL,
    open            DOUBLE,
    high            DOUBLE,
    low             DOUBLE,
    close           DOUBLE,
    pre_close       DOUBLE,
    volume          DOUBLE,
    amount          DOUBLE,
    turnover        DOUBLE,
    adj_factor      DOUBLE,
    limit_up_price  DOUBLE,
    limit_down_price DOUBLE,
    price_cap       DOUBLE,
    pct_chg         DOUBLE,
    amplitude       DOUBLE,
    close_position  DOUBLE,
    is_limit_up     BOOLEAN,
    is_limit_down   BOOLEAN,
    is_touch_limit  BOOLEAN,
    is_broken_limit BOOLEAN,
    is_st_limit_suspect BOOLEAN,
    is_listing_window   BOOLEAN,
    is_no_limit_day     BOOLEAN,
    source          VARCHAR DEFAULT 'sina',
    PRIMARY KEY (stock_code, trade_date)
);

CREATE TABLE IF NOT EXISTS dim_stock (
    code            VARCHAR PRIMARY KEY,
    name            VARCHAR,
    exchange        VARCHAR,
    board           VARCHAR,
    list_date       DATE,
    delist_date     DATE,
    is_st_now       BOOLEAN,
    industry_ths    VARCHAR,
    industry_source VARCHAR,
    updated_at      TIMESTAMP
);

CREATE TABLE IF NOT EXISTS trade_calendar (
    trade_date DATE PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS suspension_period (
    stock_code VARCHAR NOT NULL,
    start_date DATE NOT NULL,
    end_date   DATE NOT NULL,
    n_days     INTEGER,
    PRIMARY KEY (stock_code, start_date)
);

CREATE TABLE IF NOT EXISTS ingest_run (
    run_id         VARCHAR PRIMARY KEY,
    started_at     TIMESTAMP,
    finished_at    TIMESTAMP,
    mode           VARCHAR,
    history_start  DATE,
    n_stocks_total INTEGER,
    n_stocks_ok    INTEGER,
    n_stocks_fail  INTEGER,
    n_rows         BIGINT,
    n_factor_fallback INTEGER,
    params_json    VARCHAR,
    status         VARCHAR
);

CREATE TABLE IF NOT EXISTS data_quality (
    run_id       VARCHAR,
    check_name   VARCHAR,
    severity     VARCHAR,
    metric_value DOUBLE,
    threshold    DOUBLE,
    passed       BOOLEAN,
    detail       VARCHAR,
    checked_at   TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_daily_date ON stock_daily (trade_date);

-- 行业归属历史（巨潮，带变更日期 → 可还原任意历史日的板块归属）
CREATE TABLE IF NOT EXISTS stock_industry (
    stock_code     VARCHAR NOT NULL,
    std            VARCHAR NOT NULL,
    l1             VARCHAR,
    l2             VARCHAR,
    l3             VARCHAR,
    effective_date TIMESTAMP NOT NULL,
    source         VARCHAR,
    PRIMARY KEY (stock_code, std, effective_date)
);

-- 迁移：早期库补列（幂等）
ALTER TABLE stock_daily ADD COLUMN IF NOT EXISTS is_no_limit_day BOOLEAN;
