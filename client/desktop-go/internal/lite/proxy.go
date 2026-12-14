package lite

import (
	"net/http"
	"net/http/httputil"
	"net/url"
	"strings"
	"time"
)

// ProxiedPrefixes are the paths the hosted server answers, the same list the
// website's Vercel config sends to the server (vercel.json rewrites). Everything
// else is the embedded web app.
var ProxiedPrefixes = []string{"/api/", "/v1/", "/download/", "/s/", "/mcp", "/.well-known/agent-card.json"}

// IsProxied reports whether a request path belongs to the HANNAH server.
func IsProxied(path string) bool {
	for _, prefix := range ProxiedPrefixes {
		if strings.HasPrefix(path, prefix) {
			// "/mcp" covers /mcp and /mcp/..., not /mcpanything.
			if prefix == "/mcp" && len(path) > len(prefix) && path[len(prefix)] != '/' {
				continue
			}
			return true
		}
	}
	return false
}

// Request headers the page's WebView adds that the server must not see.
var droppedRequestHeaders = []string{
	// WebView2 can't take a 304 from the asset handler (it hangs; Wails turns it into a 500),
	// so never ask the server for one.
	"If-None-Match", "If-Modified-Since", "If-Match", "If-Unmodified-Since", "If-Range",
	// Go's transport asks for gzip itself and decompresses, so the WebView never sees an encoding it can't take here.
	"Accept-Encoding",
	// Wails' own routing headers.
	"X-Wails-Window-Id", "X-Wails-Window-Name",
}

// NewProxy forwards the page's API calls to the HANNAH server, so the page
// keeps calling its own origin (/api/...) exactly as on the website and the
// session cookie stays first-party:
//
//   - Host, Origin and Referer are rewritten to the server's, so its
//     same-origin checks (server/accounts.js originAllowed) pass;
//   - Set-Cookie loses Domain and Secure (the cookie lives in this WebView and
//     only ever travels to this handler; the upstream hop is https);
//   - redirects that stay on the server become paths on the page's origin;
//   - responses are flushed as they arrive (long polls, event streams). Note:
//     on Windows, Wails v3 buffers a whole asset-handler response before handing
//     it to WebView2, so streams arrive at the end there; long polls still work.
func NewProxy(target *url.URL, transport http.RoundTripper) *httputil.ReverseProxy {
	if transport == nil {
		base := http.DefaultTransport.(*http.Transport).Clone()
		base.ResponseHeaderTimeout = 90 * time.Second // the account long poll is 25 s
		transport = base
	}
	targetOrigin := target.Scheme + "://" + target.Host
	return &httputil.ReverseProxy{
		Transport:     transport,
		FlushInterval: -1,
		Rewrite: func(r *httputil.ProxyRequest) {
			r.SetURL(target)
			r.Out.Host = target.Host
			for _, name := range droppedRequestHeaders {
				r.Out.Header.Del(name)
			}
			if r.In.Header.Get("Origin") != "" {
				r.Out.Header.Set("Origin", targetOrigin)
			}
			if referer := r.In.Header.Get("Referer"); referer != "" {
				if parsed, err := url.Parse(referer); err == nil {
					r.Out.Header.Set("Referer", targetOrigin+parsed.EscapedPath())
				} else {
					r.Out.Header.Del("Referer")
				}
			}
		},
		ModifyResponse: func(resp *http.Response) error {
			if cookies := resp.Header.Values("Set-Cookie"); len(cookies) > 0 {
				resp.Header.Del("Set-Cookie")
				for _, cookie := range cookies {
					resp.Header.Add("Set-Cookie", LocalCookie(cookie))
				}
			}
			if location := resp.Header.Get("Location"); location != "" {
				if parsed, err := url.Parse(location); err == nil && parsed.IsAbs() && parsed.Scheme+"://"+parsed.Host == targetOrigin {
					parsed.Scheme, parsed.Host = "", ""
					resp.Header.Set("Location", parsed.String())
				}
			}
			// Security headers meant for the website's own documents don't apply to API answers shown in the shell.
			resp.Header.Del("Strict-Transport-Security")
			resp.Header.Del("Alt-Svc")
			if resp.StatusCode == http.StatusNotModified {
				// Shouldn't happen (no conditional headers go out), but WebView2 hangs on a 304.
				resp.StatusCode = http.StatusNoContent
				resp.Status = "204 No Content"
			}
			return nil
		},
		ErrorHandler: func(w http.ResponseWriter, _ *http.Request, _ error) {
			w.Header().Set("Content-Type", "application/json; charset=utf-8")
			w.Header().Set("Cache-Control", "no-store")
			w.WriteHeader(http.StatusBadGateway)
			_, _ = w.Write([]byte(`{"error":"HANNAH Lite couldn't reach the HANNAH server. Check your internet connection and try again."}`))
		},
	}
}

// LocalCookie rewrites a server cookie for the page's origin: no Domain (the
// page isn't on the server's domain) and no Secure (the page's origin is
// http://wails.localhost); SameSite=None needs Secure, so it becomes Lax.
func LocalCookie(header string) string {
	parts := strings.Split(header, ";")
	kept := parts[:1]
	for _, part := range parts[1:] {
		attr := strings.TrimSpace(part)
		name, value, _ := strings.Cut(attr, "=")
		switch strings.ToLower(strings.TrimSpace(name)) {
		case "domain", "secure", "partitioned":
			continue
		case "samesite":
			if strings.EqualFold(strings.TrimSpace(value), "none") {
				attr = "SameSite=Lax"
			}
		}
		kept = append(kept, " "+attr)
	}
	return strings.Join(kept, ";")
}
