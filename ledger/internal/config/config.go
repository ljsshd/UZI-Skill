package config

import (
	"os"
	"strings"

	"ledger/internal/calendar"
)

type Config struct {
	Version     string
	Addr        string
	DatabaseURL string
	APIToken    string
	Calendar    *calendar.Calendar
}

// Load reads configuration from environment variables (via getenv for testability).
func Load(getenv func(string) string) Config {
	if getenv == nil {
		getenv = os.Getenv
	}
	port := strings.TrimSpace(getenv("PORT"))
	if port == "" {
		port = "8080"
	}
	version := strings.TrimSpace(getenv("LEDGER_VERSION"))
	if version == "" {
		version = "0.1.0"
	}
	return Config{
		Version:     version,
		Addr:        ":" + strings.TrimPrefix(port, ":"),
		DatabaseURL: strings.TrimSpace(getenv("DATABASE_URL")),
		APIToken:    strings.TrimSpace(getenv("LEDGER_API_TOKEN")),
		Calendar:    calendar.Builtin(),
	}
}
