package lite

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"
)

// UpdatePackage is HANNAH Lite's package name on the server (server/downloads.js).
const UpdatePackage = "windows-lite"

// Update check timing: shortly after start, then every four hours.
const (
	FirstCheckDelay = 10 * time.Second
	CheckInterval   = 4 * time.Hour
)

// Release is the server's answer to GET /download/windows-lite/latest.
type Release struct {
	Version    string `json:"version"`
	MinVersion string `json:"minVersion"`
	NotesURL   string `json:"notesUrl"`
	// DownloadURL is where the person downloads it: the server's /download/windows-lite, which redirects to the newest file.
	DownloadURL string `json:"-"`
	// Required is true when this version is older than minVersion (the page also blocks itself then).
	Required bool `json:"-"`
}

// ErrNoUpdate means this version is current (or can't be compared, like a development build).
var ErrNoUpdate = errors.New("HANNAH Lite is up to date")

// CheckForUpdate asks the server for the newest HANNAH Lite and returns it
// when it's newer than current; ErrNoUpdate when it isn't.
func CheckForUpdate(ctx context.Context, client *http.Client, server *url.URL, current string) (*Release, error) {
	if !IsReleaseVersion(current) {
		return nil, ErrNoUpdate
	}
	if client == nil {
		client = &http.Client{Timeout: 30 * time.Second}
	}
	endpoint := server.ResolveReference(&url.URL{Path: "/download/" + UpdatePackage + "/latest"})
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint.String(), nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Accept", "application/json")
	req.Header.Set("Cache-Control", "no-cache")
	req.Header.Set("User-Agent", "HANNAH-Lite/"+current)
	resp, err := client.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode == http.StatusNotFound {
		// No release has the Lite package yet.
		return nil, ErrNoUpdate
	}
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("update check: server answered %d", resp.StatusCode)
	}
	var release Release
	if err := json.NewDecoder(io.LimitReader(resp.Body, 64<<10)).Decode(&release); err != nil {
		return nil, fmt.Errorf("update check: %w", err)
	}
	release.Version = strings.TrimPrefix(strings.TrimSpace(release.Version), "v")
	if !IsReleaseVersion(release.Version) || CompareVersions(release.Version, current) <= 0 {
		return nil, ErrNoUpdate
	}
	release.MinVersion = strings.TrimPrefix(strings.TrimSpace(release.MinVersion), "v")
	release.Required = IsReleaseVersion(release.MinVersion) && CompareVersions(current, release.MinVersion) < 0
	if !strings.HasPrefix(release.NotesURL, "https://github.com/") {
		release.NotesURL = ""
	}
	release.DownloadURL = server.ResolveReference(&url.URL{Path: "/download/" + UpdatePackage}).String()
	return &release, nil
}

// RunUpdateChecks checks after FirstCheckDelay and then every CheckInterval
// until ctx ends, calling found for each newer release. A failed check is
// skipped quietly; the next one tries again.
func RunUpdateChecks(ctx context.Context, check func(context.Context) (*Release, error), found func(*Release), first, every time.Duration) {
	timer := time.NewTimer(first)
	defer timer.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-timer.C:
		}
		attempt, cancel := context.WithTimeout(ctx, time.Minute)
		release, err := check(attempt)
		cancel()
		if err == nil && release != nil {
			found(release)
		}
		timer.Reset(every)
	}
}
