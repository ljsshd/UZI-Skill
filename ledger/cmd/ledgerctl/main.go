package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"strings"
	"time"

	"ledger/internal/audit"
	"ledger/internal/calendar"
	"ledger/internal/ingest"
	"ledger/internal/ledger"
	"ledger/internal/store"
)

const version = "0.1.0"

func main() {
	os.Exit(run(os.Args[1:], os.Stdout, os.Stderr, os.Getenv))
}

func run(args []string, stdout, stderr io.Writer, getenv func(string) string) int {
	if len(args) == 0 {
		fmt.Fprintln(stderr, "usage: ledgerctl <import audit|repair dry-run|repair apply|repair rollback|version> [flags]")
		return 2
	}
	switch args[0] {
	case "version":
		fmt.Fprintln(stdout, version)
		return 0
	case "import":
		if len(args) < 2 || args[1] != "audit" {
			fmt.Fprintln(stderr, "usage: ledgerctl import audit --file <ledger.json> [--calendar <calendar.json>]")
			return 2
		}
		return runAudit(args[2:], stdout, stderr)
	case "repair":
		if len(args) < 2 {
			fmt.Fprintln(stderr, "usage: ledgerctl repair <dry-run|apply|rollback> [flags]")
			return 2
		}
		switch args[1] {
		case "dry-run":
			return runDryRun(args[2:], stdout, stderr)
		case "apply":
			return runApplyOrRollback(args[2:], stdout, stderr, getenv, false)
		case "rollback":
			return runApplyOrRollback(args[2:], stdout, stderr, getenv, true)
		default:
			fmt.Fprintf(stderr, "unknown repair subcommand %q\n", args[1])
			return 2
		}
	default:
		fmt.Fprintf(stderr, "unknown command %q\n", args[0])
		return 2
	}
}

func loadCalendar(path string) (*calendar.Calendar, error) {
	if strings.TrimSpace(path) == "" {
		return calendar.Builtin(), nil
	}
	return calendar.LoadFile(path)
}

func runAudit(args []string, stdout, stderr io.Writer) int {
	fs := flag.NewFlagSet("import audit", flag.ContinueOnError)
	fs.SetOutput(stderr)
	file := fs.String("file", "", "legacy ledger JSON file")
	calFile := fs.String("calendar", "", "optional calendar JSON file")
	if err := fs.Parse(args); err != nil {
		return 2
	}
	if *file == "" {
		fmt.Fprintln(stderr, "--file is required")
		return 2
	}
	data, err := os.ReadFile(*file)
	if err != nil {
		fmt.Fprintf(stderr, "read file: %v\n", err)
		return 1
	}
	cal, err := loadCalendar(*calFile)
	if err != nil {
		fmt.Fprintf(stderr, "load calendar: %v\n", err)
		return 1
	}
	rows, err := audit.ParseRows(data)
	if err != nil {
		fmt.Fprintf(stderr, "parse ledger: %v\n", err)
		return 1
	}
	report, err := audit.Analyze(rows, cal, ledger.HashBytes(data))
	if err != nil {
		fmt.Fprintf(stderr, "audit failed: %v\n", err)
		return 1
	}
	enc := json.NewEncoder(stdout)
	enc.SetEscapeHTML(false)
	enc.SetIndent("", "  ")
	if err := enc.Encode(report); err != nil {
		fmt.Fprintf(stderr, "write report: %v\n", err)
		return 1
	}
	return 0
}

func runDryRun(args []string, stdout, stderr io.Writer) int {
	fs := flag.NewFlagSet("repair dry-run", flag.ContinueOnError)
	fs.SetOutput(stderr)
	file := fs.String("file", "", "legacy ledger JSON file")
	out := fs.String("out", "", "output plan JSON path (use - for stdout)")
	calFile := fs.String("calendar", "", "optional calendar JSON file")
	if err := fs.Parse(args); err != nil {
		return 2
	}
	if *file == "" {
		fmt.Fprintln(stderr, "--file is required")
		return 2
	}
	data, err := os.ReadFile(*file)
	if err != nil {
		fmt.Fprintf(stderr, "read file: %v\n", err)
		return 1
	}
	cal, err := loadCalendar(*calFile)
	if err != nil {
		fmt.Fprintf(stderr, "load calendar: %v\n", err)
		return 1
	}
	rows, err := audit.ParseRows(data)
	if err != nil {
		fmt.Fprintf(stderr, "parse ledger: %v\n", err)
		return 1
	}
	plan, err := ingest.BuildPlan(rows, cal, ledger.HashBytes(data))
	if err != nil {
		fmt.Fprintf(stderr, "build plan: %v\n", err)
		return 1
	}
	planBytes, err := json.MarshalIndent(plan, "", "  ")
	if err != nil {
		fmt.Fprintf(stderr, "encode plan: %v\n", err)
		return 1
	}
	planBytes = append(planBytes, '\n')
	if *out == "" || *out == "-" {
		if _, err := stdout.Write(planBytes); err != nil {
			fmt.Fprintf(stderr, "write plan: %v\n", err)
			return 1
		}
	} else {
		if err := os.WriteFile(*out, planBytes, 0o644); err != nil {
			fmt.Fprintf(stderr, "write plan %s: %v\n", *out, err)
			return 1
		}
		fmt.Fprintf(stdout, "plan written: %s (items=%d plan_hash=%s)\n", *out, len(plan.Items), plan.PlanHash)
	}
	return 0
}

func runApplyOrRollback(args []string, stdout, stderr io.Writer, getenv func(string) string, rollback bool) int {
	name := "repair apply"
	if rollback {
		name = "repair rollback"
	}
	fs := flag.NewFlagSet(name, flag.ContinueOnError)
	fs.SetOutput(stderr)
	planPath := fs.String("plan", "", "repair plan JSON file")
	if err := fs.Parse(args); err != nil {
		return 2
	}
	if *planPath == "" {
		fmt.Fprintln(stderr, "--plan is required")
		return 2
	}
	data, err := os.ReadFile(*planPath)
	if err != nil {
		fmt.Fprintf(stderr, "read plan: %v\n", err)
		return 1
	}
	var plan ingest.Plan
	if err := json.Unmarshal(data, &plan); err != nil {
		fmt.Fprintf(stderr, "parse plan: %v\n", err)
		return 1
	}
	if err := ingest.VerifyPlan(&plan); err != nil {
		fmt.Fprintf(stderr, "verify plan: %v\n", err)
		return 1
	}
	dsn := strings.TrimSpace(getenv("DATABASE_URL"))
	if dsn == "" {
		action := "apply"
		if rollback {
			action = "rollback"
		}
		fmt.Fprintf(stderr, "ERROR: DATABASE_URL is not set; refusing to %s repair without database (no fake success)\n", action)
		return 1
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	st, err := store.Open(ctx, dsn)
	if err != nil {
		fmt.Fprintf(stderr, "ERROR: database unavailable; repair not %s: %v\n", map[bool]string{false: "applied", true: "rolled back"}[rollback], err)
		return 1
	}
	defer st.Close()
	var events int
	if rollback {
		events, err = st.RollbackRepair(ctx, &plan)
	} else {
		events, err = st.ApplyRepair(ctx, &plan)
	}
	if err != nil {
		if errors.Is(err, ingest.ErrPlanHashMismatch) || errors.Is(err, ingest.ErrInvalidPlan) {
			fmt.Fprintf(stderr, "verify plan: %v\n", err)
			return 1
		}
		fmt.Fprintf(stderr, "database write failed: %v\n", err)
		return 1
	}
	status := "applied"
	if rollback {
		status = "rolled_back"
	}
	resp := map[string]any{
		"status":    status,
		"plan_hash": plan.PlanHash,
		"events":    events,
	}
	b, _ := json.MarshalIndent(resp, "", "  ")
	fmt.Fprintln(stdout, string(b))
	return 0
}
