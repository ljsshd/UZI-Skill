package ledger

import (
	"bytes"
	"encoding/json"
	"fmt"
	"strings"
)

// Money is an integer amount in minor units (cents, 1/100 of a currency unit).
// Money decisions deliberately never use float64. Parsing is exact decimal-string
// parsing with at most two fractional digits.
type Money int64

// ParseMoney parses a decimal string such as "10.50" into integer cents.
func ParseMoney(s string) (Money, error) {
	s = strings.TrimSpace(s)
	if s == "" {
		return 0, fmt.Errorf("empty money value")
	}
	neg := false
	if s[0] == '-' || s[0] == '+' {
		neg = s[0] == '-'
		s = s[1:]
	}
	if s == "" {
		return 0, fmt.Errorf("invalid money value")
	}
	parts := strings.Split(s, ".")
	if len(parts) > 2 {
		return 0, fmt.Errorf("invalid money value %q: multiple decimal points", s)
	}
	whole := parts[0]
	if whole == "" {
		return 0, fmt.Errorf("invalid money value %q", s)
	}
	frac := ""
	if len(parts) == 2 {
		frac = parts[1]
		if len(frac) > 2 {
			return 0, fmt.Errorf("invalid money value %q: more than 2 decimal places", s)
		}
	}
	for i := 0; i < len(whole); i++ {
		if whole[i] < '0' || whole[i] > '9' {
			return 0, fmt.Errorf("invalid money value %q", s)
		}
	}
	for i := 0; i < len(frac); i++ {
		if frac[i] < '0' || frac[i] > '9' {
			return 0, fmt.Errorf("invalid money value %q", s)
		}
	}
	for len(frac) < 2 {
		frac += "0"
	}
	var wholeV int64
	for i := 0; i < len(whole); i++ {
		wholeV = wholeV*10 + int64(whole[i]-'0')
	}
	var fracV int64
	for i := 0; i < len(frac); i++ {
		fracV = fracV*10 + int64(frac[i]-'0')
	}
	total := wholeV*100 + fracV
	if neg {
		total = -total
	}
	return Money(total), nil
}

// String formats cents as a fixed two-decimal decimal string.
func (m Money) String() string {
	v := int64(m)
	neg := v < 0
	if neg {
		v = -v
	}
	out := fmt.Sprintf("%d.%02d", v/100, v%100)
	if neg {
		return "-" + out
	}
	return out
}

// MarshalJSON encodes Money as a decimal string (never a float).
func (m Money) MarshalJSON() ([]byte, error) {
	return json.Marshal(m.String())
}

// UnmarshalJSON accepts a JSON string or number; rejects floats/exponents because
// JSON numbes are parsed textually and exactness is enforced.
func (m *Money) UnmarshalJSON(b []byte) error {
	b = bytes.TrimSpace(b)
	if string(b) == "null" {
		*m = 0
		return nil
	}
	var s string
	if len(b) > 0 && b[0] == '"' {
		if err := json.Unmarshal(b, &s); err != nil {
			return err
		}
	} else {
		// Do not decode through float64. Validate textual number directly.
		s = string(b)
	}
	v, err := ParseMoney(s)
	if err != nil {
		return err
	}
	*m = v
	return nil
}

// Decimal is a read-only exact decimal string used for non-settlement ledger
// fields (scores, coverage, historical prices). It never uses float64.
type Decimal string

func (d *Decimal) UnmarshalJSON(b []byte) error {
	b = bytes.TrimSpace(b)
	if string(b) == "null" || len(b) == 0 {
		*d = ""
		return nil
	}
	var s string
	if b[0] == '"' {
		if err := json.Unmarshal(b, &s); err != nil {
			return err
		}
	} else {
		s = string(b)
	}
	s = strings.TrimSpace(s)
	if s == "" {
		*d = ""
		return nil
	}
	if err := validateNumberText(s); err != nil {
		return err
	}
	*d = Decimal(s)
	return nil
}

func (d Decimal) MarshalJSON() ([]byte, error) {
	if d == "" {
		return []byte("null"), nil
	}
	return json.Marshal(string(d))
}

func validateNumberText(s string) error {
	if s == "" {
		return fmt.Errorf("empty decimal")
	}
	i := 0
	if s[0] == '-' || s[0] == '+' {
		i++
	}
	if i >= len(s) {
		return fmt.Errorf("invalid decimal %q", s)
	}
	digits := 0
	dots := 0
	for ; i < len(s); i++ {
		c := s[i]
		switch {
		case c >= '0' && c <= '9':
			digits++
		case c == '.':
			dots++
			if dots > 1 {
				return fmt.Errorf("invalid decimal %q", s)
			}
		default:
			return fmt.Errorf("invalid decimal %q", s)
		}
	}
	if digits == 0 {
		return fmt.Errorf("invalid decimal %q", s)
	}
	return nil
}
