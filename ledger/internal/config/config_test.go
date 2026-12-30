package config

import "testing"

func TestLoadAddrDefaultsAndLEDGERAddr(t *testing.T) {
	env := func(m map[string]string) func(string) string {
		return func(k string) string { return m[k] }
	}
	c := Load(env(map[string]string{}))
	if c.Addr != "127.0.0.1:8080" {
		t.Fatalf("default addr=%s want 127.0.0.1:8080", c.Addr)
	}
	c = Load(env(map[string]string{"PORT": "9090"}))
	if c.Addr != "127.0.0.1:9090" {
		t.Fatalf("PORT addr=%s want 127.0.0.1:9090", c.Addr)
	}
	c = Load(env(map[string]string{"PORT": "9090", "LEDGER_ADDR": "0.0.0.0:7000"}))
	if c.Addr != "0.0.0.0:7000" {
		t.Fatalf("LEDGER_ADDR addr=%s want 0.0.0.0:7000", c.Addr)
	}
}
