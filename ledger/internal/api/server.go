package api

import (
	"context"
	"crypto/subtle"
	"errors"
	"net/http"
	"strings"
	"time"

	"github.com/gin-gonic/gin"

	"ledger/internal/config"
	"ledger/internal/ledger"
	"ledger/internal/query"
	"ledger/internal/settlement"
	"ledger/internal/webui"
)

// Backend is implemented by internal/store.Store. A nil Backend means no DB is
// configured: write endpoints must return 503, never pretend success.
type Backend interface {
	Ping(ctx context.Context) error
	SchemaVersion(ctx context.Context) (int, error)
	FindReceipt(ctx context.Context, source, key string) (contentHash string, found bool, err error)
	SaveCandidates(ctx context.Context, source, key, contentHash string, cands []ledger.Candidate) error
	SaveSettlement(ctx context.Context, source, key, contentHash string, req settlement.Request) error
	SaveGap(ctx context.Context, gap settlement.Gap) error
	ConfirmEntry(ctx context.Context, in query.EntryInput) (query.EntryRecord, bool, error)
	Dashboard(ctx context.Context) (query.Dashboard, error)
	ListCandidates(ctx context.Context, date, band string, limit int) ([]query.CandidateRow, error)
	ListPositions(ctx context.Context, status string, limit int) ([]query.PositionRow, error)
	ListGaps(ctx context.Context, status string, limit int) ([]query.GapRow, error)
	ListAudits(ctx context.Context, limit int) ([]query.AuditRow, error)
}

type CandidatesBatchRequest struct {
	Source         string             `json:"source"`
	IdempotencyKey string             `json:"idempotency_key"`
	Candidates     []ledger.Candidate `json:"candidates"`
}

func NewRouter(cfg config.Config, backend Backend) *gin.Engine {
	r := gin.New()
	r.Use(gin.Recovery())

	r.GET("/healthz", func(c *gin.Context) {
		c.JSON(http.StatusOK, gin.H{"status": "ok"})
	})
	r.GET("/readyz", func(c *gin.Context) {
		if backend == nil {
			c.JSON(http.StatusServiceUnavailable, gin.H{"status": "not_ready", "database": "unconfigured"})
			return
		}
		ctx, cancel := context.WithTimeout(c.Request.Context(), 2*time.Second)
		defer cancel()
		if err := backend.Ping(ctx); err != nil {
			c.JSON(http.StatusServiceUnavailable, gin.H{"status": "not_ready", "database": "unavailable"})
			return
		}
		v, err := backend.SchemaVersion(ctx)
		if err != nil {
			c.JSON(http.StatusServiceUnavailable, gin.H{"status": "not_ready", "database": "unavailable"})
			return
		}
		if v != config.ExpectedSchemaVersion {
			c.JSON(http.StatusServiceUnavailable, gin.H{
				"status":                  "not_ready",
				"database":                "schema_mismatch",
				"schema_version":          v,
				"expected_schema_version": config.ExpectedSchemaVersion,
			})
			return
		}
		c.JSON(http.StatusOK, gin.H{"status": "ready", "database": "ok", "schema_version": v})
	})
	r.GET("/version", func(c *gin.Context) {
		c.JSON(http.StatusOK, gin.H{"service": "ledger", "version": cfg.Version})
	})

	api := r.Group("/api/v1")
	api.Use(BearerAuth(cfg.APIToken))
	api.POST("/candidates/batch", func(c *gin.Context) {
		handleCandidates(c, backend)
	})
	api.POST("/settlements/submit", func(c *gin.Context) {
		handleSettlement(c, backend, cfg)
	})
	api.POST("/entries/confirm", func(c *gin.Context) {
		handleEntryConfirm(c, backend, cfg)
	})
	api.GET("/dashboard", func(c *gin.Context) {
		handleDashboard(c, backend)
	})
	api.GET("/candidates", func(c *gin.Context) {
		handleCandidatesList(c, backend)
	})
	api.GET("/positions", func(c *gin.Context) {
		handlePositionsList(c, backend)
	})
	api.GET("/gaps", func(c *gin.Context) {
		handleGapsList(c, backend)
	})
	api.GET("/audits", func(c *gin.Context) {
		handleAuditsList(c, backend)
	})
	// Read-only Vue UI (embedded); /api/* misses stay JSON 404 inside webui.
	r.NoRoute(gin.WrapH(webui.Handler()))
	return r
}

// BearerAuth is the placeholder Bearer authentication middleware. If APIToken
// is configured, a matching "Authorization: Bearer <token>" is required. If it
// is empty (local/dev placeholder), requests pass through; production must set
// LEDGER_API_TOKEN.
func BearerAuth(token string) gin.HandlerFunc {
	return func(c *gin.Context) {
		if token == "" {
			c.Next()
			return
		}
		auth := c.GetHeader("Authorization")
		const prefix = "Bearer "
		if !strings.HasPrefix(auth, prefix) {
			c.AbortWithStatusJSON(http.StatusUnauthorized, gin.H{"error": "unauthorized"})
			return
		}
		got := strings.TrimSpace(strings.TrimPrefix(auth, prefix))
		if subtle.ConstantTimeCompare([]byte(got), []byte(token)) != 1 {
			c.AbortWithStatusJSON(http.StatusUnauthorized, gin.H{"error": "unauthorized"})
			return
		}
		c.Next()
	}
}

func handleCandidates(c *gin.Context, backend Backend) {
	var req CandidatesBatchRequest
	if err := c.ShouldBindJSON(&req); err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": "invalid_json", "message": err.Error()})
		return
	}
	req.Source = strings.TrimSpace(req.Source)
	req.IdempotencyKey = strings.TrimSpace(req.IdempotencyKey)
	if req.Source == "" || req.IdempotencyKey == "" {
		c.JSON(http.StatusBadRequest, gin.H{"error": "invalid_request", "message": "source and idempotency_key are required"})
		return
	}
	for i := range req.Candidates {
		req.Candidates[i].Date = strings.TrimSpace(req.Candidates[i].Date)
		req.Candidates[i].Code = strings.TrimSpace(req.Candidates[i].Code)
	}
	if err := ledger.ValidateCandidates(req.Candidates); err != nil {
		code := "invalid_candidates"
		switch {
		case errors.Is(err, ledger.ErrTooManyCandidates):
			code = "too_many_daily_candidates"
		case errors.Is(err, ledger.ErrDuplicateCandidate):
			code = "duplicate_candidate"
		}
		c.JSON(http.StatusBadRequest, gin.H{"error": code, "message": err.Error()})
		return
	}
	if backend == nil {
		c.JSON(http.StatusServiceUnavailable, gin.H{"error": "database_unavailable", "message": "no database configured; candidate batch not recorded"})
		return
	}
	contentHash, err := ledger.HashContent(struct {
		Source         string             `json:"source"`
		IdempotencyKey string             `json:"idempotency_key"`
		Candidates     []ledger.Candidate `json:"candidates"`
	}{req.Source, req.IdempotencyKey, req.Candidates})
	if err != nil {
		c.JSON(http.StatusInternalServerError, gin.H{"error": "internal_error"})
		return
	}
	ctx := c.Request.Context()
	existing, found, err := backend.FindReceipt(ctx, req.Source, req.IdempotencyKey)
	if err != nil {
		c.JSON(http.StatusServiceUnavailable, gin.H{"error": "database_unavailable", "message": err.Error()})
		return
	}
	if found {
		if existing != contentHash {
			c.JSON(http.StatusConflict, gin.H{"error": "idempotency_conflict", "message": "idempotency_key reused with different content"})
			return
		}
		c.JSON(http.StatusOK, gin.H{"status": "replayed", "source": req.Source, "idempotency_key": req.IdempotencyKey, "count": len(req.Candidates)})
		return
	}
	if err := backend.SaveCandidates(ctx, req.Source, req.IdempotencyKey, contentHash, req.Candidates); err != nil {
		if errors.Is(err, ledger.ErrIdempotencyConflict) {
			c.JSON(http.StatusConflict, gin.H{"error": "idempotency_conflict", "message": "idempotency_key reused with different content"})
			return
		}
		c.JSON(http.StatusServiceUnavailable, gin.H{"error": "database_unavailable", "message": err.Error()})
		return
	}
	c.JSON(http.StatusCreated, gin.H{"status": "accepted", "source": req.Source, "idempotency_key": req.IdempotencyKey, "count": len(req.Candidates)})
}

func handleSettlement(c *gin.Context, backend Backend, cfg config.Config) {
	var req settlement.Request
	if err := c.ShouldBindJSON(&req); err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": "invalid_json", "message": err.Error()})
		return
	}
	req.Source = strings.TrimSpace(req.Source)
	req.IdempotencyKey = strings.TrimSpace(req.IdempotencyKey)
	if req.Source == "" || req.IdempotencyKey == "" {
		c.JSON(http.StatusBadRequest, gin.H{"error": "invalid_request", "message": "source and idempotency_key are required"})
		return
	}
	cal := cfg.Calendar
	if cal == nil {
		cal = defaultCalendar()
	}
	res, err := settlement.Validate(req, cal)
	if err != nil {
		if errors.Is(err, settlement.ErrSettlementDateMismatch) && res.Gap != nil {
			if backend == nil {
				c.JSON(http.StatusServiceUnavailable, gin.H{
					"error":   "database_unavailable",
					"message": "no database configured; settlement gap not recorded",
				})
				return
			}
			if saveErr := backend.SaveGap(c.Request.Context(), *res.Gap); saveErr != nil {
				c.JSON(http.StatusServiceUnavailable, gin.H{
					"error":   "database_unavailable",
					"message": saveErr.Error(),
				})
				return
			}
			c.JSON(http.StatusUnprocessableEntity, gin.H{
				"status":             "rejected",
				"error":              "settlement_date_mismatch",
				"message":            err.Error(),
				"expected_exit_date": res.ExpectedExitDate,
				"gap":                res.Gap,
			})
			return
		}
		c.JSON(http.StatusBadRequest, gin.H{"error": "invalid_settlement", "message": err.Error()})
		return
	}
	if backend == nil {
		c.JSON(http.StatusServiceUnavailable, gin.H{"error": "database_unavailable", "message": "no database configured; settlement not recorded"})
		return
	}
	contentHash, err := ledger.HashContent(struct {
		Source         string             `json:"source"`
		IdempotencyKey string             `json:"idempotency_key"`
		Request        settlement.Request `json:"request"`
	}{req.Source, req.IdempotencyKey, req})
	if err != nil {
		c.JSON(http.StatusInternalServerError, gin.H{"error": "internal_error"})
		return
	}
	existing, found, err := backend.FindReceipt(c.Request.Context(), req.Source, req.IdempotencyKey)
	if err != nil {
		c.JSON(http.StatusServiceUnavailable, gin.H{"error": "database_unavailable", "message": err.Error()})
		return
	}
	if found {
		if existing != contentHash {
			c.JSON(http.StatusConflict, gin.H{"error": "idempotency_conflict", "message": "idempotency_key reused with different content"})
			return
		}
		c.JSON(http.StatusOK, gin.H{"status": "replayed", "expected_exit_date": res.ExpectedExitDate})
		return
	}
	if err := backend.SaveSettlement(c.Request.Context(), req.Source, req.IdempotencyKey, contentHash, req); err != nil {
		if errors.Is(err, ledger.ErrIdempotencyConflict) {
			c.JSON(http.StatusConflict, gin.H{"error": "idempotency_conflict", "message": "idempotency_key reused with different content"})
			return
		}
		c.JSON(http.StatusServiceUnavailable, gin.H{"error": "database_unavailable", "message": err.Error()})
		return
	}
	c.JSON(http.StatusCreated, gin.H{"status": "accepted", "expected_exit_date": res.ExpectedExitDate})
}
