package main

import (
	"context"
	"log"
	"os"
	"time"

	"ledger/internal/api"
	"ledger/internal/config"
	"ledger/internal/store"
)

func main() {
	cfg := config.Load(os.Getenv)
	var backend api.Backend
	if cfg.DatabaseURL != "" {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		st, err := store.Open(ctx, cfg.DatabaseURL)
		cancel()
		if err != nil {
			// Do not fake readiness: keep backend nil so /readyz returns 503
			// and write endpoints return 503 until DB is available.
			log.Printf("WARNING: database unavailable, starting without DB: %v", err)
		} else {
			vctx, vcancel := context.WithTimeout(context.Background(), 5*time.Second)
			version, verr := st.SchemaVersion(vctx)
			vcancel()
			if verr != nil {
				st.Close()
				log.Fatalf("ERROR: schema version check failed; refusing to serve without migration verification: %v", verr)
			}
			if version < config.ExpectedSchemaVersion {
				st.Close()
				log.Fatalf("ERROR: database schema version %d is older than expected %d; run migrations (no auto-migrate, refusing traffic)", version, config.ExpectedSchemaVersion)
			}
			defer st.Close()
			backend = st
		}
	} else {
		log.Printf("WARNING: DATABASE_URL not set; /readyz and write endpoints will return 503")
	}
	router := api.NewRouter(cfg, backend)
	log.Printf("ledger server %s listening on %s", cfg.Version, cfg.Addr)
	if err := router.Run(cfg.Addr); err != nil {
		log.Fatalf("server error: %v", err)
	}
}
