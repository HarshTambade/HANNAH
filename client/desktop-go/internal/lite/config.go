// Package lite holds the platform-neutral parts of HANNAH Lite, the small
// Windows shell (Go + WebView2) that runs the web app: where its files live,
// which server it talks to, the asset handler with its API proxy, and the
// update check. The window, tray and single-instance wiring that needs Wails
// lives in package main (main_windows.go).
package lite

import (
	"encoding/json"
	"errors"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"strings"
)

// AppDirName is the folder under %APPDATA% that holds HANNAH Lite's files.
const AppDirName = "HANNAH Lite"

// DefaultServerURL is the hosted HANNAH server, the same one the Electron app
// and the phone apps use (client/src/config/site.ts DEFAULT_SITE_URL).
const DefaultServerURL = "https://hannah.eliteforums.in"

// Window size limits and defaults, in device-independent pixels.
const (
	MinWidth      = 900
	MinHeight     = 620
	DefaultWidth  = 1280
	DefaultHeight = 840
)

// DataDir is %APPDATA%\HANNAH Lite (os.UserConfigDir elsewhere, for tests and development).
func DataDir() (string, error) {
	base, err := os.UserConfigDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(base, AppDirName), nil
}

// Settings are the person's choices, kept in settings.json.
type Settings struct {
	// ServerURL overrides the HANNAH server (HANNAH_SERVER_URL wins over it).
	ServerURL string `json:"serverUrl,omitempty"`
	// CloseToTray keeps HANNAH running in the tray when the window is closed. Off by default.
	CloseToTray bool `json:"closeToTray"`
	// SkippedVersion is the update the person chose "Later" for; they aren't asked about it again.
	SkippedVersion string `json:"skippedVersion,omitempty"`
}

// WindowState is the window's last size and place, kept in window.json.
type WindowState struct {
	X         int  `json:"x"`
	Y         int  `json:"y"`
	Width     int  `json:"width"`
	Height    int  `json:"height"`
	Maximised bool `json:"maximised,omitempty"`
}

// Rect is an area of the desktop (a screen's work area), in the same units as WindowState.
type Rect struct{ X, Y, Width, Height int }

// ReadJSON fills value from a JSON file. A missing file is not an error (value is left as it was).
func ReadJSON(path string, value any) error {
	data, err := os.ReadFile(path)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	return json.Unmarshal(data, value)
}

// WriteJSON writes value to path atomically (a temporary file, then a rename), creating the folder.
func WriteJSON(path string, value any) error {
	data, err := json.MarshalIndent(value, "", "  ")
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return err
	}
	tmp, err := os.CreateTemp(filepath.Dir(path), "."+filepath.Base(path)+".*")
	if err != nil {
		return err
	}
	defer os.Remove(tmp.Name())
	if _, err := tmp.Write(append(data, '\n')); err != nil {
		tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	return os.Rename(tmp.Name(), path)
}

// Restore turns a saved window state into the one to open with: the defaults
// when nothing usable was saved, at least the minimum size, no bigger than the
// screen it's on, and placed only if its title bar is still on one of the
// screens (a monitor may have been unplugged). ok=false means "center it".
func Restore(saved *WindowState, screens []Rect) (state WindowState, ok bool) {
	state = WindowState{Width: DefaultWidth, Height: DefaultHeight}
	if saved == nil || saved.Width <= 0 || saved.Height <= 0 {
		return state, false
	}
	state.Width = max(saved.Width, MinWidth)
	state.Height = max(saved.Height, MinHeight)
	state.Maximised = saved.Maximised
	for _, screen := range screens {
		// The top 40 pixels of the window (its title bar) must overlap this screen enough to grab it.
		left, right := max(saved.X, screen.X), min(saved.X+state.Width, screen.X+screen.Width)
		top, bottom := max(saved.Y, screen.Y), min(saved.Y+40, screen.Y+screen.Height)
		if right-left >= 100 && bottom-top >= 20 {
			state.X, state.Y = saved.X, saved.Y
			state.Width = min(state.Width, max(screen.Width, MinWidth))
			state.Height = min(state.Height, max(screen.Height, MinHeight))
			return state, true
		}
	}
	return state, false
}

// ResolveServerURL picks the HANNAH server: HANNAH_SERVER_URL, then settings.json,
// then the build's default. It must be https (http only for this computer, for development).
func ResolveServerURL(env, configured, buildDefault string) (*url.URL, error) {
	for _, candidate := range []string{env, configured, buildDefault, DefaultServerURL} {
		candidate = strings.TrimSpace(candidate)
		if candidate == "" {
			continue
		}
		parsed, err := ParseServerURL(candidate)
		if err != nil {
			return nil, err
		}
		return parsed, nil
	}
	return nil, errors.New("no server URL")
}

// ParseServerURL checks a server URL and reduces it to scheme://host[:port].
func ParseServerURL(raw string) (*url.URL, error) {
	parsed, err := url.Parse(strings.TrimRight(strings.TrimSpace(raw), "/"))
	if err != nil || parsed.Host == "" {
		return nil, fmt.Errorf("%q is not a server URL (expected https://host)", raw)
	}
	if parsed.User != nil {
		return nil, fmt.Errorf("%q must not contain a user name or password", raw)
	}
	switch parsed.Scheme {
	case "https":
	case "http":
		if !isLoopbackHost(parsed.Hostname()) {
			return nil, fmt.Errorf("%q must use https (http is allowed only for localhost)", raw)
		}
	default:
		return nil, fmt.Errorf("%q must use https", raw)
	}
	if parsed.Path != "" || parsed.RawQuery != "" || parsed.Fragment != "" {
		return nil, fmt.Errorf("%q must be just the server's address, without a path", raw)
	}
	return &url.URL{Scheme: parsed.Scheme, Host: parsed.Host}, nil
}

func isLoopbackHost(host string) bool {
	return host == "localhost" || host == "127.0.0.1" || host == "::1"
}
