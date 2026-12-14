package lite

import (
	"errors"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
	"testing/fstest"
)

var testServer, _ = url.Parse("https://hannah.example")

func testHandler(opened *[]string) http.Handler {
	assets := fstest.MapFS{
		"index.html":           {Data: []byte(`<!doctype html><html><head><meta charset="utf-8"><script src="/boot.js"></script></head><body></body></html>`)},
		"assets/index-abc.js":  {Data: []byte(`console.log(1)`)},
		"boot.js":              {Data: []byte(`void 0`)},
		"manifest.webmanifest": {Data: []byte(`{}`)},
		"sw.js":                {Data: []byte(`self`)},
	}
	proxy := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("X-Proxied", r.URL.Path)
		w.WriteHeader(http.StatusTeapot)
	})
	return NewHandler(HandlerOptions{
		Assets:  assets,
		Server:  testServer,
		Proxy:   proxy,
		Version: "1.9.0",
		OpenExternal: func(target string) error {
			if strings.Contains(target, "fail") {
				return errors.New("no browser")
			}
			*opened = append(*opened, target)
			return nil
		},
	})
}

func get(h http.Handler, method, target string) *httptest.ResponseRecorder {
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequest(method, "http://wails.localhost"+target, nil))
	return rec
}

func TestHandlerServesTheAppWithSPAFallback(t *testing.T) {
	var opened []string
	h := testHandler(&opened)
	for _, p := range []string{"/", "/index.html", "/chat", "/settings/account"} {
		rec := get(h, http.MethodGet, p)
		body := rec.Body.String()
		if rec.Code != http.StatusOK || !strings.HasPrefix(rec.Header().Get("Content-Type"), "text/html") {
			t.Fatalf("%s: %d %s", p, rec.Code, rec.Header().Get("Content-Type"))
		}
		if !strings.Contains(body, `<head><script src="/__hannah-lite.js"></script><meta charset="utf-8">`) {
			t.Fatalf("%s: bridge not first in head: %s", p, body)
		}
		if rec.Header().Get("Cache-Control") != "no-store" || rec.Header().Get("ETag") != "" || rec.Header().Get("Last-Modified") != "" {
			t.Fatalf("%s: caching headers %v", p, rec.Header())
		}
	}
	rec := get(h, http.MethodGet, "/assets/index-abc.js")
	if rec.Code != 200 || rec.Body.String() != "console.log(1)" || !strings.Contains(rec.Header().Get("Content-Type"), "javascript") || !strings.Contains(rec.Header().Get("Cache-Control"), "immutable") {
		t.Fatalf("asset: %d %v", rec.Code, rec.Header())
	}
	if rec := get(h, http.MethodGet, "/manifest.webmanifest"); rec.Header().Get("Content-Type") != "application/manifest+json" {
		t.Fatalf("manifest type %q", rec.Header().Get("Content-Type"))
	}
	for _, p := range []string{"/models/avatar.draco.glb", "/draco/gltf/draco_decoder.wasm", "/assets/webllm.worker-abc.js"} {
		if rec := get(h, http.MethodGet, p); rec.Code != http.StatusTeapot || rec.Header().Get("X-Proxied") != p {
			t.Fatalf("%s: a file left out of the exe must come from the server, got %d", p, rec.Code)
		}
	}
	if rec := get(h, http.MethodGet, "/sw.js"); rec.Code != http.StatusNotFound {
		t.Fatalf("the website's service worker must not install in the shell, got %d", rec.Code)
	}
	if rec := get(h, http.MethodGet, "/../../etc/passwd"); rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), "__hannah-lite.js") {
		t.Fatalf("path traversal: %d", rec.Code)
	}
	if rec := get(h, http.MethodPost, "/chat"); rec.Code != http.StatusMethodNotAllowed {
		t.Fatalf("POST to the app: %d", rec.Code)
	}
}

func TestHandlerSendsServerPathsToTheProxy(t *testing.T) {
	var opened []string
	h := testHandler(&opened)
	for _, p := range []string{"/api/version", "/v1/models", "/download/windows-lite/latest", "/s/abc"} {
		rec := get(h, http.MethodGet, p)
		if rec.Code != http.StatusTeapot || rec.Header().Get("X-Proxied") != p {
			t.Fatalf("%s: %d %v", p, rec.Code, rec.Header())
		}
	}
}

func TestBridgeScript(t *testing.T) {
	var opened []string
	rec := get(testHandler(&opened), http.MethodGet, BridgeScriptPath)
	body := rec.Body.String()
	if rec.Code != 200 || !strings.Contains(rec.Header().Get("Content-Type"), "javascript") {
		t.Fatalf("%d %v", rec.Code, rec.Header())
	}
	for _, want := range []string{`"version":"1.9.0"`, `"server":"https://hannah.example"`, `"shell":"windows-lite"`, `"__hannahLite"`, `"/__hannah-lite/open"`} {
		if !strings.Contains(body, want) {
			t.Errorf("bridge script lacks %s", want)
		}
	}
	if !strings.Contains(BridgeScript(`1.0.0"</script>`, "https://x"), `1.0.0\"\u003c/script\u003e`) {
		t.Error("the version isn't escaped in the bridge script")
	}
}

func TestInjectBridgeOnce(t *testing.T) {
	once := InjectBridge([]byte(`<HTML><HEAD></HEAD></HTML>`))
	if string(InjectBridge(once)) != string(once) || !strings.Contains(string(once), `<HEAD><script src="/__hannah-lite.js"></script>`) {
		t.Fatalf("%s", once)
	}
}

func postOpen(h http.Handler, body string, site string) *httptest.ResponseRecorder {
	rec := httptest.NewRecorder()
	req := httptest.NewRequest(http.MethodPost, "http://wails.localhost"+OpenPath, strings.NewReader(body))
	req.Header.Set("Content-Type", "application/json")
	if site != "" {
		req.Header.Set("Sec-Fetch-Site", site)
	}
	h.ServeHTTP(rec, req)
	return rec
}

func TestOpenExternal(t *testing.T) {
	var opened []string
	h := testHandler(&opened)
	if rec := postOpen(h, `{"url":"/download/windows-lite"}`, "same-origin"); rec.Code != http.StatusNoContent {
		t.Fatalf("relative: %d %s", rec.Code, rec.Body.String())
	}
	if rec := postOpen(h, `{"url":"https://github.com/HarshTambade/HANNAH/releases"}`, ""); rec.Code != http.StatusNoContent {
		t.Fatalf("absolute: %d", rec.Code)
	}
	if rec := postOpen(h, `{"url":"mailto:support@hannah.app"}`, ""); rec.Code != http.StatusNoContent {
		t.Fatalf("mailto: %d", rec.Code)
	}
	want := []string{"https://hannah.example/download/windows-lite", "https://github.com/HarshTambade/HANNAH/releases", "mailto:support@hannah.app"}
	if strings.Join(opened, " ") != strings.Join(want, " ") {
		t.Fatalf("opened %v", opened)
	}
	for _, bad := range []string{`{"url":"file:///C:/Windows/System32/calc.exe"}`, `{"url":"javascript:alert(1)"}`, `{"url":"//evil.example/x"}`, `{"url":"relative/path"}`, `{"url":""}`, `not json`, `{"url":"ms-settings:"}`} {
		if rec := postOpen(h, bad, "same-origin"); rec.Code != http.StatusBadRequest {
			t.Errorf("%s: %d", bad, rec.Code)
		}
	}
	if rec := postOpen(h, `{"url":"https://example.com"}`, "cross-site"); rec.Code != http.StatusForbidden {
		t.Errorf("cross-site: %d", rec.Code)
	}
	if rec := postOpen(h, `{"url":"https://fail.example"}`, ""); rec.Code != http.StatusInternalServerError {
		t.Errorf("browser failure: %d", rec.Code)
	}
	if rec := get(h, http.MethodGet, OpenPath); rec.Code != http.StatusMethodNotAllowed {
		t.Errorf("GET: %d", rec.Code)
	}
	if len(opened) != 3 {
		t.Fatalf("refused links were opened: %v", opened)
	}
}

func TestHandlerWithoutAClientBuild(t *testing.T) {
	h := NewHandler(HandlerOptions{Assets: fstest.MapFS{".gitkeep": {}}, Server: testServer, Proxy: http.NotFoundHandler()})
	rec := get(h, http.MethodGet, "/")
	if rec.Code != 200 || !strings.Contains(rec.Body.String(), "no app inside") {
		t.Fatalf("%d %s", rec.Code, rec.Body.String())
	}
}
