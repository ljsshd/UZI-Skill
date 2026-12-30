-- +goose Up
-- +goose StatementBegin
CREATE TABLE IF NOT EXISTS trade_entries (
    id                  BIGSERIAL PRIMARY KEY,
    source              TEXT NOT NULL,
    idempotency_key     TEXT NOT NULL,
    code                TEXT NOT NULL,
    name                TEXT,
    entry_date          DATE NOT NULL,
    expected_exit_date  DATE NOT NULL,
    calendar_id         TEXT NOT NULL,
    quantity            BIGINT NOT NULL CHECK (quantity > 0),
    price_cents         BIGINT NOT NULL CHECK (price_cents > 0),
    amount_cents        BIGINT NOT NULL CHECK (amount_cents > 0),
    status              TEXT NOT NULL DEFAULT 'CONFIRMED',
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT trade_entries_source_idempotency_key_key UNIQUE (source, idempotency_key)
);
CREATE INDEX IF NOT EXISTS idx_trade_entries_code ON trade_entries (code);
CREATE INDEX IF NOT EXISTS idx_trade_entries_entry_date ON trade_entries (entry_date);
-- +goose StatementEnd

-- +goose StatementBegin
ALTER TABLE positions ADD COLUMN IF NOT EXISTS entry_id BIGINT REFERENCES trade_entries(id);
ALTER TABLE positions ADD COLUMN IF NOT EXISTS expected_exit_date DATE;
ALTER TABLE positions ADD COLUMN IF NOT EXISTS calendar_id TEXT;
CREATE INDEX IF NOT EXISTS idx_positions_entry_id ON positions (entry_id);
-- +goose StatementEnd

-- +goose StatementBegin
ALTER TABLE ledger_events DROP CONSTRAINT IF EXISTS ledger_events_event_type_check;
ALTER TABLE ledger_events ADD CONSTRAINT ledger_events_event_type_check
    CHECK (event_type IN ('SETTLEMENT', 'VOID_SETTLEMENT', 'CORRECTION', 'IMPORT', 'CANDIDATE_BATCH', 'ENTRY_CONFIRMED'));
-- +goose StatementEnd

-- +goose StatementBegin
CREATE UNIQUE INDEX IF NOT EXISTS uq_settlement_gaps_open
    ON settlement_gaps (code, entry_date, expected_exit_date, received_price_date)
    WHERE status = 'OPEN';
-- +goose StatementEnd

-- +goose Down
-- +goose StatementBegin
DROP INDEX IF EXISTS uq_settlement_gaps_open;
-- +goose StatementEnd

-- +goose StatementBegin
ALTER TABLE ledger_events DROP CONSTRAINT IF EXISTS ledger_events_event_type_check;
ALTER TABLE ledger_events ADD CONSTRAINT ledger_events_event_type_check
    CHECK (event_type IN ('SETTLEMENT', 'VOID_SETTLEMENT', 'CORRECTION', 'IMPORT', 'CANDIDATE_BATCH'));
-- +goose StatementEnd

-- +goose StatementBegin
ALTER TABLE positions DROP COLUMN IF EXISTS calendar_id;
ALTER TABLE positions DROP COLUMN IF EXISTS expected_exit_date;
ALTER TABLE positions DROP COLUMN IF EXISTS entry_id;
-- +goose StatementEnd

-- +goose StatementBegin
DROP TABLE IF EXISTS trade_entries;
-- +goose StatementEnd
