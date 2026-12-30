-- +goose Up
-- +goose StatementBegin
CREATE TABLE IF NOT EXISTS ledger_events (
    id              BIGSERIAL PRIMARY KEY,
    event_id        TEXT NOT NULL UNIQUE,
    source          TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    event_type      TEXT NOT NULL CHECK (event_type IN ('SETTLEMENT', 'VOID_SETTLEMENT', 'CORRECTION', 'IMPORT', 'CANDIDATE_BATCH')),
    aggregate_type  TEXT NOT NULL,
    aggregate_id    TEXT NOT NULL,
    content_hash    TEXT NOT NULL,
    payload         JSONB NOT NULL DEFAULT '{}'::jsonb,
    occurred_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ledger_events_source_idempotency_key_key UNIQUE (source, idempotency_key)
);
CREATE INDEX IF NOT EXISTS idx_ledger_events_aggregate ON ledger_events (aggregate_type, aggregate_id);
CREATE INDEX IF NOT EXISTS idx_ledger_events_created_at ON ledger_events (created_at);

-- Append-only protection. Application role/app code must never UPDATE/DELETE
-- ledger_events; corrections are appended as VOID_SETTLEMENT / CORRECTION events.
-- Run these grants as the migration owner (replace ledger_app):
--   REVOKE UPDATE, DELETE, TRUNCATE ON TABLE ledger_events FROM ledger_app;
--   GRANT SELECT, INSERT ON TABLE ledger_events TO ledger_app;
--   REVOKE UPDATE, DELETE ON TABLE ledger_events FROM PUBLIC;
-- The trigger below also blocks accidental mutations by any role.
CREATE OR REPLACE FUNCTION ledger_events_no_update_delete()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'ledger_events is append-only: % is forbidden; append VOID_SETTLEMENT/CORRECTION instead', TG_OP;
END;
$$;
DROP TRIGGER IF EXISTS trg_ledger_events_no_update_delete ON ledger_events;
CREATE TRIGGER trg_ledger_events_no_update_delete
BEFORE UPDATE OR DELETE ON ledger_events
FOR EACH ROW EXECUTE FUNCTION ledger_events_no_update_delete();
-- +goose StatementEnd

-- +goose StatementBegin
CREATE TABLE IF NOT EXISTS import_batches (
    id              BIGSERIAL PRIMARY KEY,
    source          TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    content_hash    TEXT NOT NULL,
    file_sha256     TEXT,
    status          TEXT NOT NULL DEFAULT 'ACCEPTED',
    report          JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT import_batches_source_idempotency_key_key UNIQUE (source, idempotency_key)
);
-- +goose StatementEnd

-- +goose StatementBegin
CREATE TABLE IF NOT EXISTS import_staging (
    id          BIGSERIAL PRIMARY KEY,
    batch_id    BIGINT NOT NULL REFERENCES import_batches(id),
    row_index   INTEGER NOT NULL,
    row_data    JSONB NOT NULL,
    status      TEXT NOT NULL DEFAULT 'STAGED',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (batch_id, row_index)
);
-- +goose StatementEnd

-- +goose StatementBegin
CREATE TABLE IF NOT EXISTS repair_runs (
    id             BIGSERIAL PRIMARY KEY,
    plan_hash      TEXT NOT NULL,
    mode           TEXT NOT NULL CHECK (mode IN ('APPLY', 'ROLLBACK')),
    status         TEXT NOT NULL,
    file_sha256    TEXT,
    plan           JSONB NOT NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (plan_hash, mode)
);
-- +goose StatementEnd

-- +goose StatementBegin
CREATE TABLE IF NOT EXISTS audit_runs (
    id           BIGSERIAL PRIMARY KEY,
    file_sha256  TEXT NOT NULL,
    calendar_id  TEXT NOT NULL,
    report       JSONB NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- +goose StatementEnd

-- +goose StatementBegin
CREATE TABLE IF NOT EXISTS audit_findings (
    id            BIGSERIAL PRIMARY KEY,
    audit_run_id  BIGINT NOT NULL REFERENCES audit_runs(id),
    severity      TEXT NOT NULL,
    finding_type  TEXT NOT NULL,
    row_index     INTEGER,
    row_date      DATE,
    code          TEXT,
    detail        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- +goose StatementEnd

-- +goose StatementBegin
CREATE TABLE IF NOT EXISTS trading_calendar (
    calendar_date DATE PRIMARY KEY,
    is_trading    BOOLEAN NOT NULL,
    note          TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO trading_calendar (calendar_date, is_trading, note) VALUES
    ('2026-12-25', true,  'Friday trading day'),
    ('2026-12-28', true,  'Monday; next trading day after 2026-12-25'),
    ('2026-12-29', true,  'trading day'),
    ('2026-12-30', true,  'trading day'),
    ('2026-12-31', true,  'trading day'),
    ('2027-01-01', false, 'New Year holiday (closed)'),
    ('2027-01-04', true,  'Monday trading day')
ON CONFLICT (calendar_date) DO NOTHING;
-- +goose StatementEnd

-- +goose StatementBegin
CREATE TABLE IF NOT EXISTS ingest_receipts (
    id              BIGSERIAL PRIMARY KEY,
    source          TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    content_hash    TEXT NOT NULL,
    payload         JSONB NOT NULL DEFAULT '{}'::jsonb,
    status          TEXT NOT NULL DEFAULT 'ACCEPTED',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ingest_receipts_source_idempotency_key_key UNIQUE (source, idempotency_key)
);
-- +goose StatementEnd

-- +goose StatementBegin
CREATE TABLE IF NOT EXISTS positions (
    id                BIGSERIAL PRIMARY KEY,
    code              TEXT NOT NULL,
    name              TEXT,
    opened_date       DATE,
    quantity          BIGINT NOT NULL DEFAULT 0,
    avg_cost_cents    BIGINT NOT NULL DEFAULT 0,
    status            TEXT NOT NULL DEFAULT 'UNCONFIRMED',
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- +goose StatementEnd

-- +goose StatementBegin
CREATE TABLE IF NOT EXISTS daily_candidates (
    id               BIGSERIAL PRIMARY KEY,
    candidate_date   DATE NOT NULL,
    code             TEXT NOT NULL,
    name             TEXT,
    score            NUMERIC,
    coverage         NUMERIC,
    band             TEXT,
    buy_price_cents  BIGINT,
    stop_cents       BIGINT,
    target_cents     BIGINT,
    source           TEXT NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT daily_candidates_date_code_key UNIQUE (candidate_date, code)
);
-- +goose StatementEnd

-- +goose StatementBegin
CREATE TABLE IF NOT EXISTS settlement_gaps (
    id                   BIGSERIAL PRIMARY KEY,
    code                 TEXT NOT NULL,
    entry_date           DATE NOT NULL,
    expected_exit_date   DATE NOT NULL,
    received_price_date  DATE NOT NULL,
    reason               TEXT NOT NULL,
    status               TEXT NOT NULL DEFAULT 'OPEN',
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- +goose StatementEnd

-- +goose Down
DROP TABLE IF EXISTS settlement_gaps;
DROP TABLE IF EXISTS daily_candidates;
DROP TABLE IF EXISTS positions;
DROP TABLE IF EXISTS ingest_receipts;
DROP TABLE IF EXISTS trading_calendar;
DROP TABLE IF EXISTS audit_findings;
DROP TABLE IF EXISTS audit_runs;
DROP TABLE IF EXISTS repair_runs;
DROP TABLE IF EXISTS import_staging;
DROP TABLE IF EXISTS import_batches;
DROP TRIGGER IF EXISTS trg_ledger_events_no_update_delete ON ledger_events;
DROP FUNCTION IF EXISTS ledger_events_no_update_delete();
DROP TABLE IF EXISTS ledger_events;
