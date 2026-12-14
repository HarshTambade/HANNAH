package lite

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"io/fs"
	"mime"
	"net/http"
	"net/url"
	"path"
	"strings"
)

// Paths the shell itself answers.
const (
	BridgeScriptPath = "/__hannah-lite.js"
	OpenPath         = "/__hannah-lite/open"
)

// HandlerOptions configures the shell's asset handler.
type HandlerOptions struct {
	// Assets is the built web app (client/dist).
	Assets fs.FS
	// Server is the HANNAH server the API calls go to.
	Server *url.URL
	// Proxy forwards API calls to Server (NewProxy).
	Proxy http.Handler
	// Version is this build's version (client/package.json), given to the page.
	Version string
	// OpenExternal opens a URL in the default browser.
	OpenExternal func(string) error
}

// NewHandler serves the embedded web app with a fallback to index.html for
// the app's own routes (/chat, /settings …), forwards the server's paths
// (IsProxied) and files that weren't embedded to the HANNAH server, and adds the small bridge the page uses to
// recognize the shell (window.__hannahLite) and open links in the browser.
func NewHandler(options HandlerOptions) http.Handler {
	index, indexErr := fs.ReadFile(options.Assets, "index.html")
	if indexErr == nil {
		index = InjectBridge(index)
	}
	bridge := BridgeScript(options.Version, options.Server.String())

	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		p := r.URL.Path
		switch {
		case p == BridgeScriptPath:
			w.Header().Set("Content-Type", "text/javascript; charset=utf-8")
			w.Header().Set("Cache-Control", "no-store")
			_, _ = io.WriteString(w, bridge)
			return
		case p == OpenPath:
			serveOpen(w, r, options)
			return
		case IsProxied(p):
			options.Proxy.ServeHTTP(w, r)
			return
		}

		if r.Method != http.MethodGet && r.Method != http.MethodHead {
			http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
			return
		}
		name := strings.TrimPrefix(path.Clean("/"+p), "/")
		if name == "sw.js" {
			// The website's offline worker would keep serving this build's files after the shell is updated.
			http.NotFound(w, r)
			return
		}
		if name != "" && name != "index.html" {
			if data, err := fs.ReadFile(options.Assets, name); err == nil {
				serveBytes(w, r, name, data, cacheControl(name))
				return
			}
			// A file the build left out to keep the exe small (the 3D avatar, the Draco decoder, the
			// in-browser model worker; see build.mjs) comes from the HANNAH website, which serves the
			// same files. Anything without an extension is one of the app's routes.
			if path.Ext(name) != "" {
				options.Proxy.ServeHTTP(w, r)
				return
			}
		}
		if indexErr != nil {
			serveBytes(w, r, "index.html", []byte(missingClientPage), "no-store")
			return
		}
		serveBytes(w, r, "index.html", index, "no-store")
	})
}

func cacheControl(name string) string {
	// Vite's hashed bundles never change; everything else may with the next build.
	if strings.HasPrefix(name, "assets/") {
		return "public, max-age=31536000, immutable"
	}
	return "no-cache"
}

// serveBytes writes a file without Last-Modified or ETag: WebView2 can't take a 304 from the asset handler.
func serveBytes(w http.ResponseWriter, r *http.Request, name string, data []byte, cache string) {
	contentType := mime.TypeByExtension(path.Ext(name))
	switch {
	case path.Ext(name) == ".webmanifest":
		contentType = "application/manifest+json"
	case path.Ext(name) == ".wasm":
		contentType = "application/wasm"
	case contentType == "":
		contentType = http.DetectContentType(data)
	}
	w.Header().Set("Content-Type", contentType)
	w.Header().Set("Content-Length", fmt.Sprint(len(data)))
	w.Header().Set("Cache-Control", cache)
	w.Header().Set("X-Content-Type-Options", "nosniff")
	if r.Method == http.MethodHead {
		w.WriteHeader(http.StatusOK)
		return
	}
	_, _ = w.Write(data)
}

// InjectBridge loads the bridge script first thing in <head>, before the app's own scripts.
func InjectBridge(index []byte) []byte {
	tag := []byte(`<script src="` + BridgeScriptPath + `"></script>`)
	if bytes.Contains(index, tag) {
		return index
	}
	lower := bytes.ToLower(index)
	if at := bytes.Index(lower, []byte("<head>")); at >= 0 {
		at += len("<head>")
		return append(append(append([]byte{}, index[:at]...), tag...), index[at:]...)
	}
	return append(tag, index...)
}

// BridgeScript is window.__hannahLite and the link handling: links and
// window.open calls that leave the app (another site, or the server's own
// /download and /s pages) open in the default browser instead of a bare
// WebView window.
func BridgeScript(version, server string) string {
	info, _ := json.Marshal(map[string]string{"version": version, "server": server, "shell": "windows-lite"})
	return `(function () {
  "use strict";
  var info = ` + string(info) + `;
  function openExternal(url) {
    return fetch(` + jsString(OpenPath) + `, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ url: String(url) }) })
      .then(function (response) { return response.ok; }, function () { return false; });
  }
  function external(href) {
    var url;
    try { url = new URL(href, location.href); } catch (error) { return null; }
    if (url.origin === location.origin) return /^\/(download|s)\//.test(url.pathname) ? url.pathname + url.search : null;
    return /^(https?|mailto):$/.test(url.protocol) ? url.href : null;
  }
  Object.defineProperty(window, "__hannahLite", { value: Object.freeze({ version: info.version, server: info.server, shell: info.shell, openExternal: openExternal }), enumerable: false });
  document.addEventListener("click", function (event) {
    if (event.defaultPrevented || event.button !== 0) return;
    var link = event.target && event.target.closest ? event.target.closest("a[href]") : null;
    if (!link || link.hasAttribute("download")) return;
    var target = external(link.href);
    if (!target) return;
    event.preventDefault();
    void openExternal(target);
  });
  var open = window.open;
  window.open = function (href) {
    var target = href == null ? null : external(String(href));
    if (target) { void openExternal(target); return null; }
    return open.apply(window, arguments);
  };
})();
`
}

func jsString(value string) string {
	data, _ := json.Marshal(value)
	return string(data)
}

// serveOpen opens a link from the page in the default browser. Relative paths
// (/download/windows-lite) are on the HANNAH server; only http, https and mailto open.
func serveOpen(w http.ResponseWriter, r *http.Request, options HandlerOptions) {
	if r.Method != http.MethodPost {
		http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
		return
	}
	// Only the page itself: a same-origin fetch (browsers always send Sec-Fetch-Site; WebView2 does too).
	if site := r.Header.Get("Sec-Fetch-Site"); site != "" && site != "same-origin" {
		http.Error(w, "Forbidden", http.StatusForbidden)
		return
	}
	var body struct {
		URL string `json:"url"`
	}
	if err := json.NewDecoder(io.LimitReader(r.Body, 8192)).Decode(&body); err != nil {
		http.Error(w, "Bad request", http.StatusBadRequest)
		return
	}
	target, err := ExternalURL(body.URL, options.Server)
	if err != nil {
		http.Error(w, err.Error(), http.StatusBadRequest)
		return
	}
	if options.OpenExternal == nil || options.OpenExternal(target) != nil {
		http.Error(w, "Couldn't open the browser", http.StatusInternalServerError)
		return
	}
	w.WriteHeader(http.StatusNoContent)
}

// ExternalURL resolves a link for the default browser: a path is on the server; only http, https and mailto are allowed.
func ExternalURL(raw string, server *url.URL) (string, error) {
	raw = strings.TrimSpace(raw)
	parsed, err := url.Parse(raw)
	if err != nil || raw == "" {
		return "", fmt.Errorf("not a link")
	}
	if !parsed.IsAbs() {
		if !strings.HasPrefix(raw, "/") || strings.HasPrefix(raw, "//") {
			return "", fmt.Errorf("not a link")
		}
		parsed = server.ResolveReference(parsed)
	}
	switch parsed.Scheme {
	case "https", "http":
		if parsed.Host == "" {
			return "", fmt.Errorf("not a link")
		}
	case "mailto":
	default:
		return "", fmt.Errorf("only web and email links open outside HANNAH")
	}
	return parsed.String(), nil
}

const missingClientPage = `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>HANNAH Lite</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0c0e14;color:#e2e8f0;font:16px/1.6 "Segoe UI",system-ui,sans-serif}main{max-width:32rem;padding:2rem}</style></head>
<body><main><h1>This build of HANNAH Lite has no app inside</h1><p>It was built without the web client. Build it with <code>npm run desktop:lite</code> in the client folder, which builds the client first.</p></main></body></html>`
