package api

import (
	"net/http"
	"strconv"
	"strings"

	"github.com/gin-gonic/gin"

	"ledger/internal/calendar"
	"ledger/internal/query"
)

func calendarInfoFromBuiltin() query.CalendarInfo {
	m := calendar.BuiltinMetadata()
	return query.CalendarInfo{
		ID:            m.ID,
		Version:       m.Version,
		CoverageStart: m.CoverageStart,
		CoverageEnd:   m.CoverageEnd,
		Count:         m.TradingDayCount,
	}
}

func parseLimit(c *gin.Context) (int, bool) {
	raw := strings.TrimSpace(c.Query("limit"))
	if raw == "" {
		return 100, true
	}
	n, err := strconv.Atoi(raw)
	if err != nil || n <= 0 || n > 500 {
		c.JSON(http.StatusBadRequest, gin.H{"error": "invalid_limit", "message": "limit must be an integer between 1 and 500"})
		return 0, false
	}
	return n, true
}

func dbUnavailable(c *gin.Context, msg string) {
	if msg == "" {
		msg = "database unavailable"
	}
	c.JSON(http.StatusServiceUnavailable, gin.H{"error": "database_unavailable", "message": msg})
}

func handleDashboard(c *gin.Context, backend Backend) {
	if backend == nil {
		dbUnavailable(c, "no database configured; dashboard unavailable")
		return
	}
	d, err := backend.Dashboard(c.Request.Context())
	if err != nil {
		dbUnavailable(c, err.Error())
		return
	}
	if d.CandidatesByBand == nil {
		d.CandidatesByBand = map[string]int64{}
	}
	if d.RecentEvents == nil {
		d.RecentEvents = []query.RecentEvent{}
	}
	d.Calendar = calendarInfoFromBuiltin()
	c.JSON(http.StatusOK, d)
}

func handleCandidatesList(c *gin.Context, backend Backend) {
	date := strings.TrimSpace(c.Query("date"))
	if date != "" {
		if _, err := calendar.ParseDate(date); err != nil {
			c.JSON(http.StatusBadRequest, gin.H{"error": "invalid_date", "message": "date must be YYYY-MM-DD"})
			return
		}
	}
	band := strings.TrimSpace(c.Query("band"))
	limit, ok := parseLimit(c)
	if !ok {
		return
	}
	if backend == nil {
		dbUnavailable(c, "no database configured; candidates unavailable")
		return
	}
	items, err := backend.ListCandidates(c.Request.Context(), date, band, limit)
	if err != nil {
		dbUnavailable(c, err.Error())
		return
	}
	if items == nil {
		items = []query.CandidateRow{}
	}
	c.JSON(http.StatusOK, gin.H{"items": items, "count": len(items)})
}

func handlePositionsList(c *gin.Context, backend Backend) {
	status := strings.TrimSpace(c.Query("status"))
	limit, ok := parseLimit(c)
	if !ok {
		return
	}
	if backend == nil {
		dbUnavailable(c, "no database configured; positions unavailable")
		return
	}
	items, err := backend.ListPositions(c.Request.Context(), status, limit)
	if err != nil {
		dbUnavailable(c, err.Error())
		return
	}
	if items == nil {
		items = []query.PositionRow{}
	}
	c.JSON(http.StatusOK, gin.H{"items": items, "count": len(items)})
}

func handleGapsList(c *gin.Context, backend Backend) {
	status := strings.TrimSpace(c.Query("status"))
	limit, ok := parseLimit(c)
	if !ok {
		return
	}
	if backend == nil {
		dbUnavailable(c, "no database configured; gaps unavailable")
		return
	}
	items, err := backend.ListGaps(c.Request.Context(), status, limit)
	if err != nil {
		dbUnavailable(c, err.Error())
		return
	}
	if items == nil {
		items = []query.GapRow{}
	}
	c.JSON(http.StatusOK, gin.H{"items": items, "count": len(items)})
}

func handleAuditsList(c *gin.Context, backend Backend) {
	limit, ok := parseLimit(c)
	if !ok {
		return
	}
	if backend == nil {
		dbUnavailable(c, "no database configured; audits unavailable")
		return
	}
	items, err := backend.ListAudits(c.Request.Context(), limit)
	if err != nil {
		dbUnavailable(c, err.Error())
		return
	}
	if items == nil {
		items = []query.AuditRow{}
	}
	c.JSON(http.StatusOK, gin.H{"items": items, "count": len(items)})
}
