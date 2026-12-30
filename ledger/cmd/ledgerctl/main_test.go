package main

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

const ledgerFixture = `{"rows":[
  {"date":"2026-12-25","code":"600000","name":"A","band":"A","nextDate":"2026-12-29","exitPrice":10.5,"settled":true,"settleStatus":"SETTLED"},
  {"date":"2026-12-25","code":"600000","name":"A","band":"A","nextDate":"2026-12-28","exitPrice":10.5,"settled":true,"settleStatus":"SETTLED"},
  {"date":"2026-12-28","code":"000001","name":"B","band":"B","nextDate":"2026-12-29","settled":false,"settleStatus":"GAP","failureReason":"gap sample"}
]}`

func writeFixture(t *testing.T) string {
	t.Helper()
	dir := t.TempDir()
	p := filepath.Join(dir, "ledger.json")
	if err := os.WriteFile(p, []byte(ledgerFixture), 0o644); err != nil {
		t.Fatal(err)
	}
	return p
}

func TestAuditCommandDeterministic(t *testing.T) {
	file := writeFixture(t)
	var out1, out2, errBuf bytes.Buffer
	code := run([]string{"import", "audit", "--file", file}, &out1, &errBuf, func(string) string { return "" })
	if code != 0 {
		t.Fatalf("audit exit=%d stderr=%s", code, errBuf.String())
	}
	code = run([]string{"import", "audit", "--file", file}, &out2, &errBuf, func(string) string { return "" })
	if code != 0 {
		t.Fatalf("audit 2 exit=%d stderr=%s", code, errBuf.String())
	}
	if out1.String() != out2.String() {
		t.Fatalf("audit output not deterministic:\n%s\n%s", out1.String(), out2.String())
	}
	var report map[string]any
	if err := json.Unmarshal(out1.Bytes(), &report); err != nil {
		t.Fatalf("report json: %v", err)
	}
	if report["total_rows"].(float64) != 3 {
		t.Fatalf("total_rows: %v", report["total_rows"])
	}
	if report["pollution_count"].(float64) != 1 {
		t.Fatalf("pollution_count: %v", report["pollution_count"])
	}
	if report["duplicate_group_count"].(float64) != 1 {
		t.Fatalf("duplicate_group_count: %v", report["duplicate_group_count"])
	}
	if _, ok := report["file_sha256"].(string); !ok {
		t.Fatalf("missing file_sha256")
	}
}

func TestRepairDryRunAndApplyWithoutDBFails(t *testing.T) {
	file := writeFixture(t)
	dir := t.TempDir()
	planPath := filepath.Join(dir, "plan.json")
	var out, errBuf bytes.Buffer
	code := run([]string{"repair", "dry-run", "--file", file, "--out", planPath}, &out, &errBuf, func(string) string { return "" })
	if code != 0 {
		t.Fatalf("dry-run exit=%d stderr=%s", code, errBuf.String())
	}
	planBytes, err := os.ReadFile(planPath)
	if err != nil {
		t.Fatal(err)
	}
	var plan map[string]any
	if err := json.Unmarshal(planBytes, &plan); err != nil {
		t.Fatalf("plan json: %v", err)
	}
	if plan["plan_hash"] == "" || plan["plan_hash"] == nil {
		t.Fatalf("missing plan_hash")
	}
	items := plan["items"].([]any)
	if len(items) != 1 {
		t.Fatalf("expected 1 item got %d", len(items))
	}
	item := items[0].(map[string]any)
	if item["action"] != "VOID_SETTLEMENT" || item["keep_gap"] != true {
		t.Fatalf("unexpected item: %+v", item)
	}

	// apply without DATABASE_URL must fail non-zero and not fake success.
	errBuf.Reset()
	out.Reset()
	code = run([]string{"repair", "apply", "--plan", planPath}, &out, &errBuf, func(string) string { return "" })
	if code == 0 {
		t.Fatalf("apply without DB must exit non-zero")
	}
	if !strings.Contains(errBuf.String(), "DATABASE_URL") {
		t.Fatalf("expected clear DATABASE_URL error, got %q", errBuf.String())
	}
	if out.Len() != 0 {
		t.Fatalf("no success output expected, got %q", out.String())
	}

	// rollback without DATABASE_URL must also fail non-zero.
	errBuf.Reset()
	out.Reset()
	code = run([]string{"repair", "rollback", "--plan", planPath}, &out, &errBuf, func(string) string { return "" })
	if code == 0 {
		t.Fatalf("rollback without DB must exit non-zero")
	}
	if !strings.Contains(errBuf.String(), "DATABASE_URL") {
		t.Fatalf("expected clear DATABASE_URL error, got %q", errBuf.String())
	}
}

func TestApplyRejectsTamperedPlan(t *testing.T) {
	file := writeFixture(t)
	dir := t.TempDir()
	planPath := filepath.Join(dir, "plan.json")
	var out, errBuf bytes.Buffer
	if code := run([]string{"repair", "dry-run", "--file", file, "--out", planPath}, &out, &errBuf, func(string) string { return "" }); code != 0 {
		t.Fatalf("dry-run failed: %s", errBuf.String())
	}
	data, _ := os.ReadFile(planPath)
	var plan map[string]any
	_ = json.Unmarshal(data, &plan)
	plan["plan_hash"] = "deadbeef"
	bad, _ := json.Marshal(plan)
	badPath := filepath.Join(dir, "bad.json")
	_ = os.WriteFile(badPath, bad, 0o644)
	errBuf.Reset()
	code := run([]string{"repair", "apply", "--plan", badPath}, &out, &errBuf, func(string) string { return "postgres://fake" })
	if code == 0 {
		t.Fatalf("tampered plan must not apply")
	}
	if !strings.Contains(errBuf.String(), "plan_hash") {
		t.Fatalf("expected plan_hash mismatch error, got %q", errBuf.String())
	}
}
