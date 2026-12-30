package ledger

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
)

// ErrIdempotencyConflict means (source, idempotency_key) was reused with
// different normalized content.
var ErrIdempotencyConflict = errors.New("idempotency key reused with different content")

type IdempotencyRecord struct {
	Source      string
	Key         string
	ContentHash string
}

// HashContent hashes a deterministic JSON encoding of v.
func HashContent(v any) (string, error) {
	b, err := json.Marshal(v)
	if err != nil {
		return "", fmt.Errorf("hash content: %w", err)
	}
	sum := sha256.Sum256(b)
	return hex.EncodeToString(sum[:]), nil
}

// HashBytes returns the hex sha256 of raw bytes.
func HashBytes(b []byte) string {
	sum := sha256.Sum256(b)
	return hex.EncodeToString(sum[:])
}

// CheckIdempotency implements same-key-same-content replay and
// same-key-different-content conflict. A nil existing record means new key.
func CheckIdempotency(existing *IdempotencyRecord, source, key, contentHash string) (replay bool, err error) {
	if existing == nil {
		return false, nil
	}
	if existing.Source != source || existing.Key != key {
		return false, fmt.Errorf("idempotency lookup mismatch: got (%s,%s)", existing.Source, existing.Key)
	}
	if existing.ContentHash == contentHash {
		return true, nil
	}
	return false, fmt.Errorf("%w: source=%s key=%s", ErrIdempotencyConflict, source, key)
}
