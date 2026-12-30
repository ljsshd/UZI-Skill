package api

import "ledger/internal/calendar"

func defaultCalendar() *calendar.Calendar { return calendar.Builtin() }
