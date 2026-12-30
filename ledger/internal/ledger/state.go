package ledger

import (
	"errors"
	"fmt"
)

// Trade/position status machine. "未确认不记成交" is enforced here: only a
// CONFIRMED trade may transition to SETTLED.
type Status string

const (
	StatusUnconfirmed Status = "UNCONFIRMED"
	StatusConfirmed   Status = "CONFIRMED"
	StatusSettled     Status = "SETTLED"
	StatusVoid        Status = "VOID"
)

type EventType string

const (
	EventConfirm EventType = "CONFIRM"
	EventSettle  EventType = "SETTLE"
	EventVoid    EventType = "VOID"
	EventCorrect EventType = "CORRECTION"
)

var ErrUnconfirmed = errors.New("trade not confirmed; settlement must not be recorded")
var ErrInvalidTransition = errors.New("invalid state transition")

// CanSettle rejects unconfirmed (and void/invalid) trades.
func CanSettle(status Status) error {
	switch status {
	case StatusConfirmed:
		return nil
	case StatusUnconfirmed, "":
		return ErrUnconfirmed
	case StatusSettled:
		return nil
	case StatusVoid:
		return fmt.Errorf("%w: void trade cannot settle", ErrInvalidTransition)
	default:
		return fmt.Errorf("%w: unknown status %q", ErrInvalidTransition, status)
	}
}

// Transition applies an event to a status and returns the next status.
func Transition(current Status, event EventType) (Status, error) {
	if current == "" {
		current = StatusUnconfirmed
	}
	if current == StatusVoid {
		if event == EventCorrect {
			// Corrections are appended events; state stays VOID.
			return StatusVoid, nil
		}
		return "", fmt.Errorf("%w: %s from VOID", ErrInvalidTransition, event)
	}
	switch event {
	case EventConfirm:
		if current != StatusUnconfirmed {
			return "", fmt.Errorf("%w: confirm from %s", ErrInvalidTransition, current)
		}
		return StatusConfirmed, nil
	case EventSettle:
		if err := CanSettle(current); err != nil {
			return "", err
		}
		return StatusSettled, nil
	case EventVoid:
		return StatusVoid, nil
	case EventCorrect:
		if current == StatusUnconfirmed {
			return "", ErrUnconfirmed
		}
		return current, nil
	default:
		return "", fmt.Errorf("%w: unknown event %q", ErrInvalidTransition, event)
	}
}
