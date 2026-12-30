package settlement

import (
	"errors"
	"fmt"
	"strings"

	"ledger/internal/calendar"
	"ledger/internal/ledger"
)

// ErrSettlementDateMismatch is the rejection rule: settlement price date must
// equal the expected exit date (next trading day of entry date). A mismatch is
// rejected and leaves a settlement gap; the wrong price is never booked.
var ErrSettlementDateMismatch = errors.New("settlement price date does not match expected exit date")
var ErrInvalidSettlement = errors.New("invalid settlement request")

type Request struct {
	Source           string       `json:"source"`
	IdempotencyKey   string       `json:"idempotency_key"`
	Code             string       `json:"code"`
	EntryDate        string       `json:"entry_date"`
	ExpectedExitDate string       `json:"expected_exit_date,omitempty"`
	PriceDate        string       `json:"price_date"`
	ExitPrice        ledger.Money `json:"exit_price"`
	ExitReason       string       `json:"exit_reason,omitempty"`
	TradeStatus      string       `json:"trade_status,omitempty"`
}

type Gap struct {
	Code              string `json:"code"`
	EntryDate         string `json:"entry_date"`
	ExpectedExitDate  string `json:"expected_exit_date"`
	ReceivedPriceDate string `json:"received_price_date"`
	Reason            string `json:"reason"`
}

type Result struct {
	Accepted         bool   `json:"accepted"`
	ExpectedExitDate string `json:"expected_exit_date"`
	Gap              *Gap   `json:"gap,omitempty"`
}

// Validate checks settlement submission. Expected exit date is always derived
// from the trading calendar as the next trading day after entry date. If a
// price date differs, the submission is rejected (ErrSettlementDateMismatch)
// and a Gap is returned for recording, without guessing a replacement price.
func Validate(req Request, cal *calendar.Calendar) (Result, error) {
	if cal == nil {
		return Result{}, fmt.Errorf("%w: nil calendar", ErrInvalidSettlement)
	}
	req.Code = strings.TrimSpace(req.Code)
	if req.Code == "" {
		return Result{}, fmt.Errorf("%w: code is required", ErrInvalidSettlement)
	}
	if strings.TrimSpace(req.EntryDate) == "" {
		return Result{}, fmt.Errorf("%w: entry_date is required", ErrInvalidSettlement)
	}
	if _, err := calendar.ParseDate(req.EntryDate); err != nil {
		return Result{}, fmt.Errorf("%w: entry_date: %v", ErrInvalidSettlement, err)
	}
	if _, err := calendar.ParseDate(req.PriceDate); err != nil {
		return Result{}, fmt.Errorf("%w: price_date: %v", ErrInvalidSettlement, err)
	}
	if req.ExitPrice <= 0 {
		return Result{}, fmt.Errorf("%w: exit_price must be positive", ErrInvalidSettlement)
	}
	// "未确认不记成交": explicit non-confirmed statuses are refused.
	if st := strings.TrimSpace(req.TradeStatus); st != "" {
		status := ledger.Status(strings.ToUpper(st))
		if status != ledger.StatusConfirmed && status != ledger.StatusSettled {
			if err := ledger.CanSettle(status); err != nil {
				return Result{}, fmt.Errorf("%w: %v", ErrInvalidSettlement, err)
			}
		}
	}
	expected, err := cal.NextTradingDay(req.EntryDate)
	if err != nil {
		return Result{}, fmt.Errorf("%w: %v", ErrInvalidSettlement, err)
	}
	if req.ExpectedExitDate != "" {
		if _, err := calendar.ParseDate(req.ExpectedExitDate); err != nil {
			return Result{}, fmt.Errorf("%w: expected_exit_date: %v", ErrInvalidSettlement, err)
		}
		if req.ExpectedExitDate != expected {
			return Result{}, fmt.Errorf("%w: expected_exit_date=%s but calendar says %s for entry_date=%s",
				ErrInvalidSettlement, req.ExpectedExitDate, expected, req.EntryDate)
		}
	}
	if req.PriceDate != expected {
		return Result{
			Accepted:         false,
			ExpectedExitDate: expected,
			Gap: &Gap{
				Code:              req.Code,
				EntryDate:         req.EntryDate,
				ExpectedExitDate:  expected,
				ReceivedPriceDate: req.PriceDate,
				Reason:            "settlement date mismatch; rejected and left as gap (no price guessed)",
			},
		}, fmt.Errorf("%w: expected=%s received=%s", ErrSettlementDateMismatch, expected, req.PriceDate)
	}
	return Result{Accepted: true, ExpectedExitDate: expected}, nil
}
