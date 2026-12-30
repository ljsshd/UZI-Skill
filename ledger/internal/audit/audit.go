package audit

import (
	"bytes"
	"encoding/json"
	"fmt"
	"sort"
	"strings"

	"ledger/internal/calendar"
	"ledger/internal/ledger"
)

// LedgerRow mirrors the historical full_sample_ledger.json row fields. Numeric
// fields use exact decimal text (never float64).
type LedgerRow struct {
	RowIndex      int            `json:"-"`
	Date          string         `json:"date"`
	Code          string         `json:"code"`
	Name          string         `json:"name"`
	Score         ledger.Decimal `json:"score"`
	Coverage      ledger.Decimal `json:"coverage"`
	BuyPrice      ledger.Decimal `json:"buyPrice"`
	Stop          ledger.Decimal `json:"stop"`
	Target        ledger.Decimal `json:"target"`
	Band          string         `json:"band"`
	NextDate      string         `json:"nextDate"`
	NextOpen      ledger.Decimal `json:"nextOpen"`
	NextHigh      ledger.Decimal `json:"nextHigh"`
	NextLow       ledger.Decimal `json:"nextLow"`
	NextClose     ledger.Decimal `json:"nextClose"`
	ExitPrice     ledger.Decimal `json:"exitPrice"`
	ExitReason    string         `json:"exitReason"`
	ReturnPct     ledger.Decimal `json:"returnPct"`
	Settled       FlexBool       `json:"settled"`
	SettleStatus  string         `json:"settleStatus"`
	FailureReason string         `json:"failureReason"`
}

type FlexBool bool

func (b *FlexBool) UnmarshalJSON(data []byte) error {
	s := strings.TrimSpace(string(data))
	switch s {
	case "null", "", `""`:
		*b = false
		return nil
	case "true", `"true"`, "1", `"1"`, `"yes"`, `"Y"`:
		*b = true
		return nil
	case "false", `"false"`, "0", `"0"`, `"no"`, `"N"`:
		*b = false
		return nil
	}
	var v bool
	if err := json.Unmarshal(data, &v); err != nil {
		return fmt.Errorf("invalid boolean %s", s)
	}
	*b = FlexBool(v)
	return nil
}

// ParseRows parses the legacy ledger file: either an array of rows or an object
// containing a "rows" array. Read-only.
func ParseRows(data []byte) ([]LedgerRow, error) {
	trimmed := bytes.TrimSpace(data)
	if len(trimmed) == 0 {
		return nil, fmt.Errorf("empty ledger file")
	}
	var rows []LedgerRow
	if trimmed[0] == '[' {
		if err := json.Unmarshal(trimmed, &rows); err != nil {
			return nil, fmt.Errorf("parse ledger rows: %w", err)
		}
	} else {
		var wrapper struct {
			Rows []LedgerRow `json:"rows"`
		}
		if err := json.Unmarshal(trimmed, &wrapper); err != nil {
			return nil, fmt.Errorf("parse ledger file: %w", err)
		}
		if wrapper.Rows == nil {
			return nil, fmt.Errorf("ledger file has no rows array")
		}
		rows = wrapper.Rows
	}
	for i := range rows {
		rows[i].RowIndex = i
	}
	return rows, nil
}

type PollutionRow struct {
	RowIndex         int    `json:"row_index"`
	Date             string `json:"date"`
	Code             string `json:"code"`
	Name             string `json:"name,omitempty"`
	NextDate         string `json:"next_date"`
	ExpectedNextDate string `json:"expected_next_date"`
	Reason           string `json:"reason"`
}

type DuplicateGroup struct {
	Date       string `json:"date"`
	Code       string `json:"code"`
	RowIndices []int  `json:"row_indices"`
	Count      int    `json:"count"`
}

type GapRow struct {
	RowIndex int    `json:"row_index"`
	Date     string `json:"date"`
	Code     string `json:"code"`
	Reason   string `json:"reason"`
}

type Report struct {
	FileSHA256          string           `json:"file_sha256"`
	CalendarID          string           `json:"calendar_id"`
	TotalRows           int              `json:"total_rows"`
	BandCounts          map[string]int   `json:"band_counts"`
	SettledCount        int              `json:"settled_count"`
	GapCount            int              `json:"gap_count"`
	PollutionCount      int              `json:"pollution_count"`
	DuplicateGroupCount int              `json:"duplicate_group_count"`
	DuplicateRowCount   int              `json:"duplicate_row_count"`
	PollutionRows       []PollutionRow   `json:"pollution_rows"`
	Duplicates          []DuplicateGroup `json:"duplicates"`
	Gaps                []GapRow         `json:"gaps"`
}

// FindPollution returns rows whose nextDate is not the calendar's next trading
// day after row.date. Rows without nextDate are not flagged.
func FindPollution(rows []LedgerRow, cal *calendar.Calendar) ([]PollutionRow, error) {
	out := make([]PollutionRow, 0)
	for _, r := range rows {
		if strings.TrimSpace(r.Date) == "" {
			return nil, fmt.Errorf("row %d: missing date", r.RowIndex)
		}
		if _, err := calendar.ParseDate(r.Date); err != nil {
			return nil, fmt.Errorf("row %d: %w", r.RowIndex, err)
		}
		nextDate := strings.TrimSpace(r.NextDate)
		if nextDate == "" {
			// Still validate calendar coverage for the row date.
			if _, err := cal.NextTradingDay(r.Date); err != nil {
				return nil, fmt.Errorf("row %d: %w", r.RowIndex, err)
			}
			continue
		}
		if _, err := calendar.ParseDate(nextDate); err != nil {
			return nil, fmt.Errorf("row %d nextDate: %w", r.RowIndex, err)
		}
		expected, err := cal.NextTradingDay(r.Date)
		if err != nil {
			return nil, fmt.Errorf("row %d: %w", r.RowIndex, err)
		}
		if nextDate != expected {
			out = append(out, PollutionRow{
				RowIndex:         r.RowIndex,
				Date:             r.Date,
				Code:             r.Code,
				Name:             r.Name,
				NextDate:         nextDate,
				ExpectedNextDate: expected,
				Reason:           "nextDate is not the next trading day after date (polluted settlement sample)",
			})
		}
	}
	sort.Slice(out, func(i, j int) bool { return out[i].RowIndex < out[j].RowIndex })
	return out, nil
}

func normalizeStatus(s string) string {
	return strings.ToLower(strings.TrimSpace(s))
}

func gapReason(r LedgerRow) (string, bool) {
	if strings.TrimSpace(r.FailureReason) != "" {
		return "failure: " + strings.TrimSpace(r.FailureReason), true
	}
	st := normalizeStatus(r.SettleStatus)
	if strings.Contains(st, "gap") || strings.Contains(st, "missing") || strings.Contains(st, "缺口") || strings.Contains(st, "待补") {
		return "settleStatus=" + r.SettleStatus, true
	}
	if bool(r.Settled) && strings.TrimSpace(string(r.ExitPrice)) == "" {
		return "settled=true but exitPrice missing (gap)", true
	}
	return "", false
}

// Analyze builds a deterministic audit report (no timestamps, sorted collections).
func Analyze(rows []LedgerRow, cal *calendar.Calendar, fileSHA256 string) (*Report, error) {
	if cal == nil {
		return nil, fmt.Errorf("nil calendar")
	}
	pollution, err := FindPollution(rows, cal)
	if err != nil {
		return nil, err
	}
	report := &Report{
		FileSHA256:          fileSHA256,
		CalendarID:          cal.ID,
		TotalRows:           len(rows),
		BandCounts:          make(map[string]int),
		PollutionRows:       pollution,
		Duplicates:          make([]DuplicateGroup, 0),
		Gaps:                make([]GapRow, 0),
		PollutionCount:      len(pollution),
		DuplicateGroupCount: 0,
		DuplicateRowCount:   0,
	}
	dupMap := make(map[string][]int)
	for _, r := range rows {
		band := strings.TrimSpace(r.Band)
		if band == "" {
			band = "UNKNOWN"
		}
		report.BandCounts[band]++
		if bool(r.Settled) {
			report.SettledCount++
		}
		if reason, ok := gapReason(r); ok {
			report.Gaps = append(report.Gaps, GapRow{
				RowIndex: r.RowIndex,
				Date:     r.Date,
				Code:     r.Code,
				Reason:   reason,
			})
		}
		key := strings.TrimSpace(r.Date) + "|" + strings.TrimSpace(r.Code)
		dupMap[key] = append(dupMap[key], r.RowIndex)
	}
	for key, indices := range dupMap {
		if len(indices) <= 1 {
			continue
		}
		sort.Ints(indices)
		parts := strings.SplitN(key, "|", 2)
		report.Duplicates = append(report.Duplicates, DuplicateGroup{
			Date:       parts[0],
			Code:       parts[1],
			RowIndices: indices,
			Count:      len(indices),
		})
		report.DuplicateGroupCount++
		report.DuplicateRowCount += len(indices)
	}
	sort.Slice(report.Duplicates, func(i, j int) bool {
		if report.Duplicates[i].Date != report.Duplicates[j].Date {
			return report.Duplicates[i].Date < report.Duplicates[j].Date
		}
		return report.Duplicates[i].Code < report.Duplicates[j].Code
	})
	sort.Slice(report.Gaps, func(i, j int) bool { return report.Gaps[i].RowIndex < report.Gaps[j].RowIndex })
	report.GapCount = len(report.Gaps)
	return report, nil
}
