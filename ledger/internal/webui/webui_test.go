package webui

import (
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"testing/fstest"
)

func testFS() fstest.MapFS {
	return fstest.MapFS{
		"index.html":              {Data: []byte("<!doctype html><html><body>APP_INDEX</body></html>")},
		"assets/index-abc123.js":  {Data: []byte("console.log('app')")},
		"assets/index-abc123.css": {Data: []byte("body{color:red}")},
		"favicon.ico":             {Data: []byte("icon")},
	}
}

func emptyDistFS() fstest.MapFS {
	return fstest.MapFS{
		".gitkeep": {Data: []byte("")},
	}
}

func doGet(h http.Handler, method, target string) *httptest.ResponseRecorder {
	req := httptest.NewRequest(method, target, nil)
	w := httptest.NewRecorder()
	h.ServeHTTP(w, req)
	return w
}

func TestPlaceholderWhenNoIndex(t *testing.T) {
	h := handler(emptyDistFS())
	w := doGet(h, http.MethodGet, "/")
	if w.Code != http.StatusOK {
		t.Fatalf("status=%d, want 200", w.Code)
	}
	if ct := w.Header().Get("Content-Type"); !strings.HasPrefix(ct, "text/html") {
		t.Fatalf("content-type=%q, want text/html", ct)
	}
	body := w.Body.String()
	if !strings.Contains(body, "尚未构建") || !strings.Contains(body, "npm run build:embed") {
		t.Fatalf("placeholder body missing build instructions: %s", body)
	}
	// Any non-api extensionless route also gets placeholder, still 200.
	w = doGet(h, http.MethodGet, "/positions")
	if w.Code != http.StatusOK {
		t.Fatalf("placeholder fallback status=%d", w.Code)
	}
}

func TestAPINotFoundAlwaysJSON(t *testing.T) {
	for name, fsys := range map[string]fstest.MapFS{"with-dist": testFS(), "empty": emptyDistFS()} {
		t.Run(name, func(t *testing.T) {
			h := handler(fsys)
			for _, target := range []string{"/api/v1/dashboard", "/api/v1/candidates", "/api/unknown", "/api"} {
				w := doGet(h, http.MethodGet, target)
				if w.Code != http.StatusNotFound {
					t.Fatalf("%s status=%d, want 404", target, w.Code)
				}
				if ct := w.Header().Get("Content-Type"); !strings.HasPrefix(ct, "application/json") {
					t.Fatalf("%s content-type=%q, want application/json", target, ct)
				}
				var body map[string]string
				if err := json.Unmarshal(w.Body.Bytes(), &body); err != nil {
					t.Fatalf("%s invalid json: %v body=%q", target, err, w.Body.String())
				}
				if body["error"] != "not_found" {
					t.Fatalf("%s body=%v, want error=not_found", target, body)
				}
			}
		})
	}
}

func TestStaticFilesAndCaching(t *testing.T) {
	h := handler(testFS())

	w := doGet(h, http.MethodGet, "/assets/index-abc123.js")
	if w.Code != http.StatusOK {
		t.Fatalf("asset status=%d", w.Code)
	}
	if got := w.Body.String(); got != "console.log('app')" {
		t.Fatalf("asset body=%q", got)
	}
	if cc := w.Header().Get("Cache-Control"); !strings.Contains(cc, "immutable") {
		t.Fatalf("asset cache-control=%q, want immutable", cc)
	}

	w = doGet(h, http.MethodGet, "/index.html")
	if w.Code != http.StatusOK {
		t.Fatalf("index status=%d", w.Code)
	}
	if cc := w.Header().Get("Cache-Control"); cc != "no-cache" {
		t.Fatalf("index cache-control=%q, want no-cache", cc)
	}
}

func TestSPAFallbackAndMissingExtensions(t *testing.T) {
	h := handler(testFS())

	w := doGet(h, http.MethodGet, "/candidates")
	if w.Code != http.StatusOK {
		t.Fatalf("spa fallback status=%d", w.Code)
	}
	if !strings.Contains(w.Body.String(), "APP_INDEX") {
		t.Fatalf("spa fallback body=%q", w.Body.String())
	}
	if cc := w.Header().Get("Cache-Control"); cc != "no-cache" {
		t.Fatalf("spa fallback cache-control=%q, want no-cache", cc)
	}

	w = doGet(h, http.MethodGet, "/assets/missing-xyz.js")
	if w.Code != http.StatusNotFound {
		t.Fatalf("missing asset status=%d, want 404", w.Code)
	}

	w = doGet(h, http.MethodGet, "/missing.png")
	if w.Code != http.StatusNotFound {
		t.Fatalf("missing png status=%d, want 404", w.Code)
	}

	// Non-GET is not SPA fallback.
	w = doGet(h, http.MethodPost, "/candidates")
	if w.Code != http.StatusMethodNotAllowed {
		t.Fatalf("post status=%d, want 405", w.Code)
	}
}

func TestRootServesIndex(t *testing.T) {
	h := handler(testFS())
	w := doGet(h, http.MethodGet, "/")
	if w.Code != http.StatusOK {
		t.Fatalf("root status=%d", w.Code)
	}
	body, _ := io.ReadAll(w.Body)
	if !strings.Contains(string(body), "APP_INDEX") {
		t.Fatalf("root body=%q", string(body))
	}
}

func TestHandlerSmoke(t *testing.T) {
	h := Handler()
	w := doGet(h, http.MethodGet, "/api/v1/positions")
	if w.Code != http.StatusNotFound {
		t.Fatalf("embedded handler api status=%d", w.Code)
	}
}
