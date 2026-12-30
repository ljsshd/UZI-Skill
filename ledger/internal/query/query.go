// Package query holds read-model DTOs shared between the HTTP API and the
// PostgreSQL store. All monetary values are decimal strings, never floats.
package query

import (
	"encoding/json"

	"ledger/internal/ledger"
)

type CalendarInfo struct {
	ID            string `json:"id"`
	Version       string `json:"version"`
	CoverageStart string `json:"coverage_start"`
	CoverageEnd   string `json:"coverage_end"`
	Count         int    `json:"count"`
}

type RecentEvent struct {
	ID            int64  `json:"id"`
	EventID       string `json:"event_id"`
	EventType     string `json:"event_type"`
	Source        string `json:"source"`
	AggregateType string `json:"aggregate_type"`
	AggregateID   string `json:"aggregate_id"`
	CreatedAt     string `json:"created_at"`
}

type Dashboard struct {
	CandidatesTotal  int64            `json:"candidates_total"`
	CandidatesByBand map[string]int64 `json:"candidates_by_band"`
	GapsOpen         int64            `json:"gaps_open"`
	GapsTotal        int64            `json:"gaps_total"`
	PositionsTotal   int64            `json:"positions_total"`
	RecentEvents     []RecentEvent    `json:"recent_events"`
	Calendar         CalendarInfo     `json:"calendar"`
}

type CandidateRow struct {
	Date      string  `json:"date"`
	Code      string  `json:"code"`
	Name      *string `json:"name"`
	Score     *string `json:"score"`
	Coverage  *string `json:"coverage"`
	Band      *string `json:"band"`
	BuyPrice  *string `json:"buy_price"`
	Stop      *string `json:"stop"`
	Target    *string `json:"target"`
	Source    string  `json:"source"`
	CreatedAt string  `json:"created_at"`
}

type PositionRow struct {
	Code             string  `json:"code"`
	Name             *string `json:"name"`
	OpenedDate       *string `json:"opened_date"`
	Quantity         int64   `json:"quantity"`
	AvgCost          string  `json:"avg_cost"`
	Status           string  `json:"status"`
	ExpectedExitDate *string `json:"expected_exit_date"`
	CalendarID       *string `json:"calendar_id"`
	EntryID          *int64  `json:"entry_id"`
	UpdatedAt        string  `json:"updated_at"`
}

type GapRow struct {
	ID                int64  `json:"id"`
	Code              string `json:"code"`
	EntryDate         string `json:"entry_date"`
	ExpectedExitDate  string `json:"expected_exit_date"`
	ReceivedPriceDate string `json:"received_price_date"`
	Reason            string `json:"reason"`
	Status            string `json:"status"`
	CreatedAt         string `json:"created_at"`
}

type AuditRow struct {
	ID         int64           `json:"id"`
	FileSHA256 string          `json:"file_sha256"`
	CalendarID string          `json:"calendar_id"`
	Report     json.RawMessage `json:"report,omitempty"`
	CreatedAt  string          `json:"created_at"`
}

// EntryInput is the normalized request passed to the store for an atomic
// entry confirmation transaction.
type EntryInput struct {
	Source           string
	IdempotencyKey   string
	ContentHash      string
	Code             string
	Name             string
	EntryDate        string
	ExpectedExitDate string
	CalendarID       string
	Quantity         int64
	Price            ledger.Money
	Amount           ledger.Money
}

// EntryRecord is the public representation of a confirmed trade entry.
type EntryRecord struct {
	ID               int64  `json:"id"`
	Code             string `json:"code"`
	Name             string `json:"name"`
	EntryDate        string `json:"entry_date"`
	ExpectedExitDate string `json:"expected_exit_date"`
	CalendarID       string `json:"calendar_id"`
	Quantity         int64  `json:"quantity"`
	Price            string `json:"price"`
	Amount           string `json:"amount"`
	Status           string `json:"status"`
}
