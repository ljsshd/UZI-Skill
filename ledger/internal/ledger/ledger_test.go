package ledger

import (
	"errors"
	"fmt"
	"testing"
)

func TestMoneyExactIntegerCents(t *testing.T) {
	cases := []struct {
		in   string
		want Money
	}{
		{"10", 1000},
		{"10.5", 1050},
		{"10.50", 1050},
		{"0.01", 1},
		{"-1.25", -125},
	}
	for _, tc := range cases {
		got, err := ParseMoney(tc.in)
		if err != nil {
			t.Fatalf("ParseMoney(%q): %v", tc.in, err)
		}
		if got != tc.want {
			t.Errorf("ParseMoney(%q)=%d want %d", tc.in, got, tc.want)
		}
	}
	for _, bad := range []string{"1.234", "abc", "1e2", "", "."} {
		if _, err := ParseMoney(bad); err == nil {
			t.Errorf("ParseMoney(%q) should fail", bad)
		}
	}
	b, err := Money(1050).MarshalJSON()
	if err != nil || string(b) != `"10.50"` {
		t.Fatalf("MarshalJSON=%s err=%v", b, err)
	}
	var m Money
	if err := m.UnmarshalJSON([]byte("12.3")); err != nil || m != 1230 {
		t.Fatalf("UnmarshalJSON 12.3 = %d err=%v", m, err)
	}
}

func TestIdempotencyReplayAndConflict(t *testing.T) {
	h1, err := HashContent(map[string]any{"a": 1, "b": "x"})
	if err != nil {
		t.Fatal(err)
	}
	h1b, _ := HashContent(map[string]any{"b": "x", "a": 1})
	if h1 != h1b {
		t.Fatalf("hash should be stable: %s != %s", h1, h1b)
	}
	existing := &IdempotencyRecord{Source: "uzi", Key: "k1", ContentHash: h1}
	replay, err := CheckIdempotency(existing, "uzi", "k1", h1)
	if err != nil || !replay {
		t.Fatalf("same content should replay: replay=%v err=%v", replay, err)
	}
	h2, _ := HashContent(map[string]any{"a": 2})
	_, err = CheckIdempotency(existing, "uzi", "k1", h2)
	if !errors.Is(err, ErrIdempotencyConflict) {
		t.Fatalf("different content should conflict, got %v", err)
	}
	replay, err = CheckIdempotency(nil, "uzi", "k2", h2)
	if err != nil || replay {
		t.Fatalf("new key should not replay: replay=%v err=%v", replay, err)
	}
}

func TestUnconfirmedStateMachine(t *testing.T) {
	s, err := Transition(StatusUnconfirmed, EventSettle)
	if !errors.Is(err, ErrUnconfirmed) {
		t.Fatalf("unconfirmed settle should error ErrUnconfirmed, got status=%s err=%v", s, err)
	}
	s, err = Transition(StatusUnconfirmed, EventConfirm)
	if err != nil || s != StatusConfirmed {
		t.Fatalf("confirm failed: %s %v", s, err)
	}
	s, err = Transition(s, EventSettle)
	if err != nil || s != StatusSettled {
		t.Fatalf("confirmed settle failed: %s %v", s, err)
	}
	if err := CanSettle(StatusUnconfirmed); !errors.Is(err, ErrUnconfirmed) {
		t.Fatalf("CanSettle unconfirmed got %v", err)
	}
	if err := CanSettle(StatusVoid); err == nil {
		t.Fatalf("void must not settle")
	}
	s, err = Transition(StatusSettled, EventVoid)
	if err != nil || s != StatusVoid {
		t.Fatalf("void failed: %s %v", s, err)
	}
	if _, err := Transition(s, EventSettle); err == nil {
		t.Fatalf("void settle must fail")
	}
}

func TestDailyCandidateCapAndDuplicate(t *testing.T) {
	mk := func(n int) []Candidate {
		out := make([]Candidate, 0, n)
		for i := 0; i < n; i++ {
			out = append(out, Candidate{
				Date: "2026-12-25",
				Code: fmt.Sprintf("%06d", i),
			})
		}
		return out
	}
	if err := ValidateCandidates(mk(10)); err != nil {
		t.Fatalf("10 candidates should be accepted: %v", err)
	}
	if err := ValidateCandidates(mk(11)); !errors.Is(err, ErrTooManyCandidates) {
		t.Fatalf("11 candidates should be rejected, got %v", err)
	}
	dup := []Candidate{{Date: "2026-12-25", Code: "600000"}, {Date: "2026-12-25", Code: "600000"}}
	if err := ValidateCandidates(dup); !errors.Is(err, ErrDuplicateCandidate) {
		t.Fatalf("duplicate should be rejected, got %v", err)
	}
	// Same code across different dates is allowed.
	ok := []Candidate{{Date: "2026-12-25", Code: "600000"}, {Date: "2026-12-28", Code: "600000"}}
	if err := ValidateCandidates(ok); err != nil {
		t.Fatalf("same code on different dates allowed: %v", err)
	}
}
