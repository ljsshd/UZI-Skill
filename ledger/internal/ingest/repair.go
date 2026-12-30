package ingest

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"sort"

	"ledger/internal/audit"
	"ledger/internal/calendar"
)

const PlanVersion = "ledger-repair-plan/v1"

var ErrPlanHashMismatch = errors.New("repair plan_hash mismatch")
var ErrInvalidPlan = errors.New("invalid repair plan")

type GapSpec struct {
	Code              string `json:"code"`
	EntryDate         string `json:"entry_date"`
	ExpectedExitDate  string `json:"expected_exit_date"`
	ReceivedNextDate  string `json:"received_next_date"`
	Reason            string `json:"reason"`
}

type PlanItem struct {
	RowIndex         int     `json:"row_index"`
	Date             string  `json:"date"`
	Code             string  `json:"code"`
	Action           string  `json:"action"`
	KeepGap          bool    `json:"keep_gap"`
	ExpectedNextDate string  `json:"expected_next_date"`
	ObservedNextDate string  `json:"observed_next_date"`
	Reason           string  `json:"reason"`
	Gap              GapSpec `json:"gap"`
}

type Plan struct {
	Version     string     `json:"version"`
	FileSHA256  string     `json:"file_sha256"`
	CalendarID  string     `json:"calendar_id"`
	Items       []PlanItem `json:"items"`
	PlanHash    string     `json:"plan_hash"`
}

// ComputePlanHash hashes canonical JSON of the plan with plan_hash blanked.
func ComputePlanHash(p Plan) (string, error) {
	p.PlanHash = ""
	if p.Items == nil {
		p.Items = []PlanItem{}
	}
	b, err := json.Marshal(p)
	if err != nil {
		return "", err
	}
	sum := sha256.Sum256(b)
	return hex.EncodeToString(sum[:]), nil
}

// BuildPlan flags polluted rows with VOID_SETTLEMENT and leaves gaps; it never
// guesses the true settlement price.
func BuildPlan(rows []audit.LedgerRow, cal *calendar.Calendar, fileSHA256 string) (*Plan, error) {
	report, err := audit.Analyze(rows, cal, fileSHA256)
	if err != nil {
		return nil, err
	}
	items := make([]PlanItem, 0, len(report.PollutionRows))
	for _, p := range report.PollutionRows {
		items = append(items, PlanItem{
			RowIndex:         p.RowIndex,
			Date:             p.Date,
			Code:             p.Code,
			Action:           "VOID_SETTLEMENT",
			KeepGap:          true,
			ExpectedNextDate: p.ExpectedNextDate,
			ObservedNextDate: p.NextDate,
			Reason:           "polluted settlement date; append VOID_SETTLEMENT and leave gap (do not guess true price)",
			Gap: GapSpec{
				Code:             p.Code,
				EntryDate:        p.Date,
				ExpectedExitDate: p.ExpectedNextDate,
				ReceivedNextDate: p.NextDate,
				Reason:           "settlement price date mismatch; pollution flagged by repair dry-run",
			},
		})
	}
	sort.Slice(items, func(i, j int) bool { return items[i].RowIndex < items[j].RowIndex })
	plan := Plan{
		Version:    PlanVersion,
		FileSHA256: fileSHA256,
		CalendarID: cal.ID,
		Items:      items,
	}
	hash, err := ComputePlanHash(plan)
	if err != nil {
		return nil, err
	}
	plan.PlanHash = hash
	return &plan, nil
}

// VerifyPlan checks structural validity and plan_hash integrity before apply/rollback.
func VerifyPlan(p *Plan) error {
	if p == nil {
		return fmt.Errorf("%w: nil plan", ErrInvalidPlan)
	}
	if p.Version != PlanVersion {
		return fmt.Errorf("%w: unsupported version %q", ErrInvalidPlan, p.Version)
	}
	if p.Items == nil {
		return fmt.Errorf("%w: items missing", ErrInvalidPlan)
	}
	for i, it := range p.Items {
		if it.Action != "VOID_SETTLEMENT" {
			return fmt.Errorf("%w: item %d unsupported action %q", ErrInvalidPlan, i, it.Action)
		}
		if !it.KeepGap {
			return fmt.Errorf("%w: item %d must keep gap", ErrInvalidPlan, i)
		}
		if it.Gap.ExpectedExitDate == "" || it.Gap.ReceivedNextDate == "" {
			return fmt.Errorf("%w: item %d gap dates required", ErrInvalidPlan, i)
		}
	}
	want, err := ComputePlanHash(*p)
	if err != nil {
		return err
	}
	if p.PlanHash == "" || want != p.PlanHash {
		return fmt.Errorf("%w: stored=%s computed=%s", ErrPlanHashMismatch, p.PlanHash, want)
	}
	return nil
}