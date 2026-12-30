// Package webui serves the embedded read-only ledger web dashboard.
package webui

import (
	"bytes"
	"embed"
	"io/fs"
	"mime"
	"net/http"
	"path"
	"strings"
	"time"
)

//go:embed all:dist
var embeddedFS embed.FS

const placeholderHTML = `<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Ledger 前端未构建</title>
<style>
body { font-family: system-ui, sans-serif; margin: 40px auto; max-width: 720px; color: #1f2933; line-height: 1.6; }
code, pre { background: #f0f4f8; border-radius: 4px; }
pre { padding: 12px; overflow-x: auto; }
</style>
</head>
<body>
<h1>Ledger 前端尚未构建</h1>
<p>未找到内嵌的 <code>dist/index.html</code>。请先在 <code>ledger/web</code> 下构建前端并拷贝到 <code>internal/webui/dist</code>：</p>
<pre>cd web
npm install
npm run build:embed</pre>
<p>或者分步执行：</p>
<pre>cd web
npm install
npm run build
node scripts/copy-dist.mjs</pre>
<p>后端 API（<code>/api/v1/...</code>）不受影响。</p>
</body>
</html>
`

// Handler returns an http.Handler backed by the embedded dashboard dist files.
func Handler() http.Handler {
	sub, err := fs.Sub(embeddedFS, "dist")
	if err != nil {
		return handler(embeddedFS)
	}
	return handler(sub)
}

// handler is the testable core: fsys is rooted at the dist directory.
func handler(fsys fs.FS) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		p := r.URL.Path

		// /api/ paths never fall through to HTML or files; always JSON 404.
		if p == "/api" || strings.HasPrefix(p, "/api/") {
			writeJSONNotFound(w)
			return
		}

		indexInfo, indexErr := fs.Stat(fsys, "index.html")
		hasIndex := indexErr == nil && indexInfo != nil && !indexInfo.IsDir()
		if !hasIndex {
			if r.Method != http.MethodGet && r.Method != http.MethodHead {
				w.Header().Set("Allow", "GET, HEAD")
				http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
				return
			}
			w.Header().Set("Content-Type", "text/html; charset=utf-8")
			w.Header().Set("Cache-Control", "no-cache")
			w.WriteHeader(http.StatusOK)
			if r.Method != http.MethodHead {
				_, _ = w.Write([]byte(placeholderHTML))
			}
			return
		}

		if r.Method != http.MethodGet && r.Method != http.MethodHead {
			w.Header().Set("Allow", "GET, HEAD")
			http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
			return
		}

		clean := path.Clean("/" + p)
		name := strings.TrimPrefix(clean, "/")
		if strings.Contains(name, "..") {
			http.NotFound(w, r)
			return
		}

		if name == "" {
			serveFile(w, r, fsys, "index.html")
			return
		}

		info, err := fs.Stat(fsys, name)
		if err == nil && info != nil && !info.IsDir() {
			serveFile(w, r, fsys, name)
			return
		}

		// Missing path with an extension is a real 404, never SPA fallback.
		if path.Ext(name) != "" {
			http.NotFound(w, r)
			return
		}

		// SPA fallback only for GET without extension.
		if r.Method == http.MethodGet {
			serveFile(w, r, fsys, "index.html")
			return
		}
		http.NotFound(w, r)
	})
}

func writeJSONNotFound(w http.ResponseWriter) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.Header().Set("Cache-Control", "no-cache")
	w.WriteHeader(http.StatusNotFound)
	_, _ = w.Write([]byte(`{"error":"not_found"}`))
}

func serveFile(w http.ResponseWriter, r *http.Request, fsys fs.FS, name string) {
	data, err := fs.ReadFile(fsys, name)
	if err != nil {
		http.NotFound(w, r)
		return
	}
	ct := mime.TypeByExtension(path.Ext(name))
	if ct == "" {
		if name == "index.html" {
			ct = "text/html; charset=utf-8"
		} else {
			ct = "application/octet-stream"
		}
	}
	w.Header().Set("Content-Type", ct)
	if strings.HasPrefix(name, "assets/") {
		// Vite emits content-hashed filenames under assets/.
		w.Header().Set("Cache-Control", "public, max-age=31536000, immutable")
	} else {
		w.Header().Set("Cache-Control", "no-cache")
	}
	if name == "index.html" {
		w.Header().Set("Cache-Control", "no-cache")
	}
	modTime := time.Time{}
	if info, statErr := fs.Stat(fsys, name); statErr == nil {
		modTime = info.ModTime()
	}
	http.ServeContent(w, r, name, modTime, bytes.NewReader(data))
}
