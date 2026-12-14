package lite

import (
	"bufio"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
	"time"
)

func TestIsProxied(t *testing.T) {
	for _, p := range []string{"/api/account/changes", "/v1/chat/completions", "/download/windows-lite/latest", "/s/abc", "/mcp", "/mcp/x", "/.well-known/agent-card.json"} {
		if !IsProxied(p) {
			t.Errorf("%s should go to the server", p)
		}
	}
	for _, p := range []string{"/", "/chat", "/assets/index-abc.js", "/apiary", "/mcpanything", "/download", "/icon.svg"} {
		if IsProxied(p) {
			t.Errorf("%s should be the web app", p)
		}
	}
}

func TestLocalCookie(t *testing.T) {
	cases := map[string]string{
		"hannah_session=hs_abc; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000; Secure": "hannah_session=hs_abc; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000",
		"a=b; Domain=.eliteforums.in; Path=/api; SameSite=None; Secure; Partitioned":     "a=b; Path=/api; SameSite=Lax",
		"hannah_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0":                     "hannah_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0",
	}
	for in, want := range cases {
		if got := LocalCookie(in); got != want {
			t.Errorf("LocalCookie(%q)\n got %q\nwant %q", in, got, want)
		}
	}
}

func newUpstream(t *testing.T, handler http.HandlerFunc) (*url.URL, func()) {
	t.Helper()
	server := httptest.NewServer(handler)
	target, _ := url.Parse(server.URL)
	return target, server.Close
}

func TestProxyRewritesRequestAndResponse(t *testing.T) {
	var seen *http.Request
	var seenBody string
	target, stop := newUpstream(t, func(w http.ResponseWriter, r *http.Request) {
		seen = r.Clone(r.Context())
		body, _ := io.ReadAll(r.Body)
		seenBody = string(body)
		w.Header().Add("Set-Cookie", "hannah_session=hs_x; Path=/; HttpOnly; SameSite=Lax; Secure")
		w.Header().Set("Location", "http://"+r.Host+"/api/next?x=1")
		w.Header().Set("Strict-Transport-Security", "max-age=1")
		w.WriteHeader(http.StatusCreated)
		_, _ = io.WriteString(w, `{"ok":true}`)
	})
	defer stop()

	proxy := NewProxy(target, nil)
	req := httptest.NewRequest(http.MethodPost, "http://wails.localhost/api/account/login?next=1", strings.NewReader(`{"email":"a@b.c"}`))
	req.Header.Set("Origin", "http://wails.localhost")
	req.Header.Set("Referer", "http://wails.localhost/settings?tab=account")
	req.Header.Set("Cookie", "hannah_session=hs_old")
	req.Header.Set("If-None-Match", `"abc"`)
	req.Header.Set("Accept-Encoding", "br")
	req.Header.Set("X-Wails-Window-Id", "1")
	rec := httptest.NewRecorder()
	proxy.ServeHTTP(rec, req)

	if rec.Code != http.StatusCreated || rec.Body.String() != `{"ok":true}` {
		t.Fatalf("response %d %q", rec.Code, rec.Body.String())
	}
	if seen.URL.Path != "/api/account/login" || seen.URL.RawQuery != "next=1" || seenBody != `{"email":"a@b.c"}` {
		t.Fatalf("forwarded %s?%s body %q", seen.URL.Path, seen.URL.RawQuery, seenBody)
	}
	origin := target.Scheme + "://" + target.Host
	if seen.Host != target.Host || seen.Header.Get("Origin") != origin || seen.Header.Get("Referer") != origin+"/settings" {
		t.Fatalf("host %q origin %q referer %q", seen.Host, seen.Header.Get("Origin"), seen.Header.Get("Referer"))
	}
	if seen.Header.Get("Cookie") != "hannah_session=hs_old" {
		t.Fatalf("cookie not forwarded: %q", seen.Header.Get("Cookie"))
	}
	if seen.Header.Get("If-None-Match") != "" || seen.Header.Get("X-Wails-Window-Id") != "" || strings.Contains(seen.Header.Get("Accept-Encoding"), "br") {
		t.Fatalf("headers that must not reach the server did: %v", seen.Header)
	}
	if got := rec.Header().Get("Set-Cookie"); got != "hannah_session=hs_x; Path=/; HttpOnly; SameSite=Lax" {
		t.Fatalf("Set-Cookie %q", got)
	}
	if got := rec.Header().Get("Location"); got != "/api/next?x=1" {
		t.Fatalf("Location %q", got)
	}
	if rec.Header().Get("Strict-Transport-Security") != "" {
		t.Fatal("HSTS passed through")
	}
}

func TestProxyKeepsOffsiteRedirects(t *testing.T) {
	target, stop := newUpstream(t, func(w http.ResponseWriter, r *http.Request) {
		http.Redirect(w, r, "https://github.com/o/r/releases/download/v1/HANNAH-Windows-Lite.exe", http.StatusFound)
	})
	defer stop()
	rec := httptest.NewRecorder()
	NewProxy(target, nil).ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "http://wails.localhost/download/windows-lite", nil))
	if rec.Code != http.StatusFound || rec.Header().Get("Location") != "https://github.com/o/r/releases/download/v1/HANNAH-Windows-Lite.exe" {
		t.Fatalf("%d %q", rec.Code, rec.Header().Get("Location"))
	}
}

func TestProxyStreamsLongPolls(t *testing.T) {
	release := make(chan struct{})
	target, stop := newUpstream(t, func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/event-stream")
		_, _ = io.WriteString(w, "data: first\n\n")
		w.(http.Flusher).Flush()
		<-release
		_, _ = io.WriteString(w, "data: second\n\n")
	})
	defer stop()
	front := httptest.NewServer(NewProxy(target, nil))
	defer front.Close()

	resp, err := http.Get(front.URL + "/api/account/changes")
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	lines := make(chan string, 4)
	go func() {
		scanner := bufio.NewScanner(resp.Body)
		for scanner.Scan() {
			if scanner.Text() != "" {
				lines <- scanner.Text()
			}
		}
		close(lines)
	}()
	select {
	case line := <-lines:
		if line != "data: first" {
			t.Fatalf("got %q", line)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("the first event was held back until the response ended")
	}
	close(release)
	if line := <-lines; line != "data: second" {
		t.Fatalf("got %q", line)
	}
}

func TestProxyAnswersWhenTheServerIsUnreachable(t *testing.T) {
	target, stop := newUpstream(t, func(http.ResponseWriter, *http.Request) {})
	stop()
	rec := httptest.NewRecorder()
	NewProxy(target, nil).ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "http://wails.localhost/api/version", nil))
	if rec.Code != http.StatusBadGateway || !strings.Contains(rec.Body.String(), "couldn't reach the HANNAH server") {
		t.Fatalf("%d %s", rec.Code, rec.Body.String())
	}
}

func TestProxyNeverReturns304(t *testing.T) {
	target, stop := newUpstream(t, func(w http.ResponseWriter, r *http.Request) { w.WriteHeader(http.StatusNotModified) })
	defer stop()
	rec := httptest.NewRecorder()
	NewProxy(target, nil).ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "http://wails.localhost/api/version", nil))
	if rec.Code == http.StatusNotModified {
		t.Fatal("a 304 reached the WebView")
	}
}
