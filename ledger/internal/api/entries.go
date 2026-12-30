package api

import (
	"errors"
	"math"
	"net/http"
	"strings"

	"github.com/gin-gonic/gin"

	"ledger/internal/calendar"
	"ledger/internal/config"
	"ledger/internal/ledger"
	"ledger/internal/query"
)

type EntryConfirmRequest struct {
	Source         string       `json:"source"`
	IdempotencyKey string       `json:"idempotency_key"`
	Code           string       `json:"code"`
	Name           string       `json:"name"`
	EntryDate      string       `json:"entry_date"`
	Quantity       int64        `json:"quantity"`
	Price          ledger.Money `json:"price"`
	Confirmed      bool         `json:"confirmed"`
}

func handleEntryConfirm(c *gin.Context, backend Backend, cfg config.Config) {
	var req EntryConfirmRequest
	if err := c.ShouldBindJSON(&req); err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": "invalid_json", "message": err.Error()})
		return
	}
	req.Source = strings.TrimSpace(req.Source)
	req.IdempotencyKey = strings.TrimSpace(req.IdempotencyKey)
	req.Code = strings.TrimSpace(req.Code)
	req.Name = strings.TrimSpace(req.Name)
	req.EntryDate = strings.TrimSpace(req.EntryDate)
	if req.Source == "" || req.IdempotencyKey == "" {
		c.JSON(http.StatusBadRequest, gin.H{"error": "invalid_request", "message": "source and idempotency_key are required"})
		return
	}
	if !req.Confirmed {
		c.JSON(http.StatusUnprocessableEntity, gin.H{
			"error":   "unconfirmed_entry_not_recorded",
			"message": "confirmed must be true; unconfirmed entry is not recorded",
		})
		return
	}
	if req.Code == "" {
		c.JSON(http.StatusBadRequest, gin.H{"error": "invalid_request", "message": "code is required"})
		return
	}
	if req.Quantity <= 0 {
		c.JSON(http.StatusBadRequest, gin.H{"error": "invalid_request", "message": "quantity must be a positive integer"})
		return
	}
	if req.Price <= 0 {
		c.JSON(http.StatusBadRequest, gin.H{"error": "invalid_price", "message": "price must be a positive decimal string"})
		return
	}
	cal := cfg.Calendar
	if cal == nil {
		cal = defaultCalendar()
	}
	open, err := cal.IsTradingDay(req.EntryDate)
	if err != nil {
		if errors.Is(err, calendar.ErrCalendarMissing) {
			c.JSON(http.StatusUnprocessableEntity, gin.H{"error": "calendar_missing", "message": err.Error()})
			return
		}
		c.JSON(http.StatusBadRequest, gin.H{"error": "invalid_entry_date", "message": err.Error()})
		return
	}
	if !open {
		c.JSON(http.StatusUnprocessableEntity, gin.H{
			"error":   "invalid_entry_date",
			"message": req.EntryDate + " is not a trading day",
		})
		return
	}
	expectedExit, err := cal.NextTradingDay(req.EntryDate)
	if err != nil {
		if errors.Is(err, calendar.ErrCalendarMissing) {
			c.JSON(http.StatusUnprocessableEntity, gin.H{"error": "calendar_missing", "message": err.Error()})
			return
		}
		c.JSON(http.StatusBadRequest, gin.H{"error": "invalid_entry_date", "message": err.Error()})
		return
	}
	priceCents := int64(req.Price)
	if priceCents > 0 && req.Quantity > math.MaxInt64/priceCents {
		c.JSON(http.StatusBadRequest, gin.H{"error": "amount_overflow", "message": "quantity * price exceeds int64 cents"})
		return
	}
	amount := ledger.Money(priceCents * req.Quantity)
	if backend == nil {
		dbUnavailable(c, "no database configured; entry not recorded")
		return
	}
	contentHash, err := ledger.HashContent(struct {
		Source         string       `json:"source"`
		IdempotencyKey string       `json:"idempotency_key"`
		Code           string       `json:"code"`
		Name           string       `json:"name"`
		EntryDate      string       `json:"entry_date"`
		Quantity       int64        `json:"quantity"`
		Price          ledger.Money `json:"price"`
		Confirmed      bool         `json:"confirmed"`
	}{
		Source: req.Source, IdempotencyKey: req.IdempotencyKey, Code: req.Code, Name: req.Name,
		EntryDate: req.EntryDate, Quantity: req.Quantity, Price: req.Price, Confirmed: req.Confirmed,
	})
	if err != nil {
		c.JSON(http.StatusInternalServerError, gin.H{"error": "internal_error"})
		return
	}
	calID := cal.ID
	if calID == "" {
		calID = "builtin-1990-2027"
	}
	rec, replayed, err := backend.ConfirmEntry(c.Request.Context(), query.EntryInput{
		Source:           req.Source,
		IdempotencyKey:   req.IdempotencyKey,
		ContentHash:      contentHash,
		Code:             req.Code,
		Name:             req.Name,
		EntryDate:        req.EntryDate,
		ExpectedExitDate: expectedExit,
		CalendarID:       calID,
		Quantity:         req.Quantity,
		Price:            req.Price,
		Amount:           amount,
	})
	if err != nil {
		if errors.Is(err, ledger.ErrIdempotencyConflict) {
			c.JSON(http.StatusConflict, gin.H{"error": "idempotency_conflict", "message": "idempotency_key reused with different content"})
			return
		}
		dbUnavailable(c, err.Error())
		return
	}
	status := "accepted"
	code := http.StatusCreated
	if replayed {
		status = "replayed"
		code = http.StatusOK
	}
	c.JSON(code, gin.H{"status": status, "entry": rec})
}
