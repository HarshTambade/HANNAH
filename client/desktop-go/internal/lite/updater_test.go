package lite

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"net/url"
	"sync/atomic"
	"testing"
	"time"
)

func latestServer(t *testing.T, status int, body string) (*url.URL, *string, func()) {
	t.Helper()
	var path string
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		path = r.URL.Path
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(status)
		_, _ = w.Write([]byte(body))
	}))
	parsed, _ := url.Parse(server.URL)
	return parsed, &path, server.Close
}

func TestCheckForUpdateFindsANewerRelease(t *testing.T) {
	server, path, stop := latestServer(t, 200, `{"package":"windows-lite","version":"1.10.0","minVersion":"1.9.5","notesUrl":"https://github.com/o/r/releases/tag/v1.10.0","downloadUrl":"/download/windows-lite"}`)
	defer stop()
	release, err := CheckForUpdate(context.Background(), nil, server, "1.9.0")
	if err != nil {
		t.Fatal(err)
	}
	if *path != "/download/windows-lite/latest" {
		t.Fatalf("asked %s", *path)
	}
	if release.Version != "1.10.0" || !release.Required || release.NotesURL == "" || release.DownloadURL != server.String()+"/download/windows-lite" {
		t.Fatalf("%+v", release)
	}
}

func TestCheckForUpdateNothingNewer(t *testing.T) {
	cases := []struct {
		name, current string
		status        int
		body          string
	}{
		{"same version", "1.9.0", 200, `{"version":"1.9.0","minVersion":"1.9.0"}`},
		{"older on the server", "2.0.0", 200, `{"version":"1.9.0"}`},
		{"no Lite release yet", "1.9.0", 404, `{"error":"No published release has this package yet."}`},
		{"development build", "dev", 200, `{"version":"9.9.9"}`},
		{"nonsense version", "1.9.0", 200, `{"version":"latest"}`},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			server, _, stop := latestServer(t, c.status, c.body)
			defer stop()
			if _, err := CheckForUpdate(context.Background(), nil, server, c.current); !errors.Is(err, ErrNoUpdate) {
				t.Fatalf("got %v", err)
			}
		})
	}
}

func TestCheckForUpdateOptionalAndUntrustedNotes(t *testing.T) {
	server, _, stop := latestServer(t, 200, `{"version":"v1.9.1","minVersion":"1.0.0","notesUrl":"https://evil.example/x"}`)
	defer stop()
	release, err := CheckForUpdate(context.Background(), nil, server, "1.9.0")
	if err != nil || release.Required || release.Version != "1.9.1" || release.NotesURL != "" {
		t.Fatalf("%+v %v", release, err)
	}
}

func TestCheckForUpdateServerError(t *testing.T) {
	server, _, stop := latestServer(t, 503, `{}`)
	defer stop()
	if _, err := CheckForUpdate(context.Background(), nil, server, "1.9.0"); err == nil || errors.Is(err, ErrNoUpdate) {
		t.Fatalf("got %v", err)
	}
}

func TestRunUpdateChecks(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	var calls atomic.Int32
	found := make(chan *Release, 4)
	go RunUpdateChecks(ctx, func(context.Context) (*Release, error) {
		if calls.Add(1) == 1 {
			return nil, errors.New("offline")
		}
		return &Release{Version: "2.0.0"}, nil
	}, func(r *Release) { found <- r }, time.Millisecond, 5*time.Millisecond)
	select {
	case r := <-found:
		if r.Version != "2.0.0" || calls.Load() < 2 {
			t.Fatalf("%+v after %d calls", r, calls.Load())
		}
	case <-time.After(5 * time.Second):
		t.Fatal("no update reported after a failed check")
	}
	cancel()
}
