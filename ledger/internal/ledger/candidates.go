package ledger

import (
	"errors"
	"fmt"
	"strings"
)

const MaxDailyCandidates = 10

var (
	ErrTooManyCandidates  = errors.New("more than 10 daily candidates")
	ErrDuplicateCandidate = errors.New("duplicate candidate for date+code")
	ErrInvalidCandidate   = errors.New("invalid candidate")
)

type Candidate struct {
	Date     string  `json:"date"`
	Code     string  `json:"code"`
	Name     string  `json:"name,omitempty"`
	Score    Decimal `json:"score,omitempty"`
	Coverage Decimal `json:"coverage,omitempty"`
	Band     string  `json:"band,omitempty"`
	BuyPrice Money   `json:"buy_price,omitempty"`
	Stop     Money   `json:"stop,omitempty"`
	Target   Money   `json:"target,omitempty"`
}

// ValidateCandidates enforces basic field validity, uniqueness of date+code,
// and the hard daily candidate cap (<=10 per date).
func ValidateCandidates(cands []Candidate) error {
	if len(cands) == 0 {
		return fmt.Errorf("%w: candidates list is empty", ErrInvalidCandidate)
	}
	perDate := make(map[string]int)
	seen := make(map[string]bool)
	for i, c := range cands {
		c.Date = strings.TrimSpace(c.Date)
		c.Code = strings.TrimSpace(c.Code)
		if _, err := parseDateStrict(c.Date); err != nil {
			return fmt.Errorf("%w: row %d: %v", ErrInvalidCandidate, i, err)
		}
		if c.Code == "" {
			return fmt.Errorf("%w: row %d: code is required", ErrInvalidCandidate, i)
		}
		if c.BuyPrice < 0 || c.Stop < 0 || c.Target < 0 {
			return fmt.Errorf("%w: row %d: negative price", ErrInvalidCandidate, i)
		}
		key := c.Date + "|" + c.Code
		if seen[key] {
			return fmt.Errorf("%w: date=%s code=%s", ErrDuplicateCandidate, c.Date, c.Code)
		}
		seen[key] = true
		perDate[c.Date]++
		if perDate[c.Date] > MaxDailyCandidates {
			return fmt.Errorf("%w: date=%s count=%d", ErrTooManyCandidates, c.Date, perDate[c.Date])
		}
	}
	return nil
}

func parseDateStrict(s string) (string, error) {
	if len(s) != 10 || s[4] != '-' || s[7] != '-' {
		return "", fmt.Errorf("invalid date %q (want YYYY-MM-DD)", s)
	}
	// Reuse simple calendar-independent check.
	for i := 0; i < len(s); i++ {
		if i == 4 || i == 7 {
			continue
		}
		if s[i] < '0' || s[i] > '9' {
			return "", fmt.Errorf("invalid date %q (want YYYY-MM-DD)", s)
		}
	}
	month := int(s[5]-'0')*10 + int(s[6]-'0')
	day := int(s[8]-'0')*10 + int(s[9]-'0')
	if month < 1 || month > 12 || day < 1 || day > 31 {
		return "", fmt.Errorf("invalid date %q", s)
	}
	return s, nil
}
