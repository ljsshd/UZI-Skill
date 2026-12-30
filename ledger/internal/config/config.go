package config

import (
	"os"
	"strings"

	"ledger/internal/calendar"
)

// ExpectedSchemaVersion is the schema version this server binary expects.
// Keep in sync with db/migrations (currently 0001_init + 0002_entry_confirm).
const ExpectedSchemaVersion = 2

type Config struct {
	Version     string
	Addr        string
	DatabaseURL string
	APIToken    string
	Calendar    *calendar.Calendar
}

func stripPortColon(port string) string {
	return strings.TrimPrefix(strings.TrimSpace(port), ":")
}

// Load reads configuration from environment variables (via getenv for testability).
// Bind address: LEDGER_ADDR wins; otherwise PORT is bound to loopback
// 127.0.0.1:<PORT> (never all interfaces); default 127.0.0.1:8080.
func Load(getenv func(string) string) Config {
	if getenv == nil {
		getenv = os.Getenv
	}
	addr := strings.TrimSpace(getenv("LEDGER_ADDR"))
	if addr == "" {
		port := strings.TrimSpace(getenv("PORT"))
		if port == "" {
			port = "8080"
		}
		addr = "127.0.0.1:" + stripPortColon(port)
	}
	version := strings.TrimSpace(getenv("LEDGER_VERSION"))
	if version == "" {
		version = "0.1.0"
	}
	return Config{
		Version:     version,
		Addr:        addr,
		DatabaseURL: strings.TrimSpace(getenv("DATABASE_URL")),
		APIToken:    strings.TrimSpace(getenv("LEDGER_API_TOKEN")),
		Calendar:    calendar.Builtin(),
	}
}
