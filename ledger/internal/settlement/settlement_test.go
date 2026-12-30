package settlement

import (
	"errors"
	"testing"

	"ledger/internal/calendar"
	"ledger/internal/ledger"
)

func TestSettlementAcceptsMatchingDate(t *testing.T) {
	req := Request{
		Code:        "600000",
		EntryDate:   "2026-12-25",
		PriceDate:   "2026-12-28",
		ExitPrice:   ledger.Money(1050),
		TradeStatus: "CONFIRMED",
	}
	res, err := Validate(req, calendar.Builtin())
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if !res.Accepted || res.ExpectedExitDate != "2026-12-28" || res.Gap != nil {
		t.Fatalf("unexpected result: %+v", res)
	}
}

func TestSettlementRejectsPollutedDate1229ForExpected1228(t *testing.T) {
	// 2026-12-25 (Fri) expected exit 2026-12-28 (Mon).
	// Receiving 2026-12-29 price is the known pollution sample: reject + gap.
	req := Request{
		Code:             "600000",
		EntryDate:        "2026-12-25",
		ExpectedExitDate: "2026-12-28",
		PriceDate:        "2026-12-29",
		ExitPrice:        ledger.Money(1120),
		TradeStatus:      "CONFIRMED",
	}
	res, err := Validate(req, calendar.Builtin())
	if !errors.Is(err, ErrSettlementDateMismatch) {
		t.Fatalf("want ErrSettlementDateMismatch, got %v", err)
	}
	if res.Accepted {
		t.Fatalf("must not accept mismatched settlement")
	}
	if res.Gap == nil {
		t.Fatalf("expected gap")
	}
	if res.Gap.ExpectedExitDate != "2026-12-28" || res.Gap.ReceivedPriceDate != "2026-12-29" {
		t.Fatalf("unexpected gap: %+v", res.Gap)
	}
}

func TestSettlementComputesExpectedAndChecksHoliday(t *testing.T) {
	req := Request{
		Code:      "000001",
		EntryDate: "2026-12-31",
		PriceDate: "2027-01-04",
		ExitPrice: ledger.Money(500),
	}
	res, err := Validate(req, calendar.Builtin())
	if err != nil {
		t.Fatal(err)
	}
	if res.ExpectedExitDate != "2027-01-04" {
		t.Fatalf("expected exit 2027-01-04 got %s", res.ExpectedExitDate)
	}
	// 2027-01-01 is a holiday: must be rejected.
	req.PriceDate = "2027-01-01"
	if _, err := Validate(req, calendar.Builtin()); !errors.Is(err, ErrSettlementDateMismatch) {
		t.Fatalf("holiday price date should be rejected, got %v", err)
	}
}

func TestSettlementRejectsExplicitWrongExpectedDateAndUnconfirmed(t *testing.T) {
	base := Request{
		Code:        "600000",
		EntryDate:   "2026-12-25",
		PriceDate:   "2026-12-28",
		ExitPrice:   ledger.Money(1050),
		TradeStatus: "UNCONFIRMED",
	}
	if _, err := Validate(base, calendar.Builtin()); !errors.Is(err, ErrInvalidSettlement) {
		t.Fatalf("unconfirmed trade must be rejected, got %v", err)
	}
	base.TradeStatus = "CONFIRMED"
	base.ExpectedExitDate = "2026-12-29"
	if _, err := Validate(base, calendar.Builtin()); !errors.Is(err, ErrInvalidSettlement) {
		t.Fatalf("wrong explicit expected date must be rejected, got %v", err)
	}
	base.ExpectedExitDate = ""
	base.ExitPrice = 0
	if _, err := Validate(base, calendar.Builtin()); !errors.Is(err, ErrInvalidSettlement) {
		t.Fatalf("zero price must be rejected, got %v", err)
	}
}
