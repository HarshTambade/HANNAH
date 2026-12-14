//go:build windows

// HANNAH Lite: the web app in a small Windows window (Go + WebView2 through
// Wails v3), as a lighter alternative to the Electron desktop app. The page
// is the website's build, so it behaves like the website: chat, AI and sync
// work against the HANNAH server; desktop-only features (computer control,
// MCP, the companion window, local models) are absent, exactly as on the web.
package main

import (
	"context"
	"errors"
	"log"
	"net/url"
	"os"
	"path/filepath"
	"sync"

	"github.com/wailsapp/wails/v3/pkg/application"
	"github.com/wailsapp/wails/v3/pkg/events"

	"github.com/HarshTambade/HANNAH/client/desktop-go/frontend"
	"github.com/HarshTambade/HANNAH/client/desktop-go/internal/lite"
)

type shell struct {
	app      *application.App
	window   *application.WebviewWindow
	server   *url.URL
	dataDir  string
	mu       sync.Mutex
	settings lite.Settings
	saved    *lite.WindowState
	quitting bool
}

func main() {
	if !requireWebView2() {
		os.Exit(1)
	}
	dataDir, err := lite.DataDir()
	if err != nil {
		log.Fatal(err)
	}
	s := &shell{dataDir: dataDir}
	if err := lite.ReadJSON(s.path("settings.json"), &s.settings); err != nil {
		log.Printf("settings.json ignored: %v", err)
	}
	var saved lite.WindowState
	if err := lite.ReadJSON(s.path("window.json"), &saved); err == nil && saved.Width > 0 {
		s.saved = &saved
	}

	server, err := lite.ResolveServerURL(os.Getenv("HANNAH_SERVER_URL"), s.settings.ServerURL, defaultServer)
	serverProblem := err
	if err != nil {
		server, _ = lite.ParseServerURL(lite.DefaultServerURL)
	}
	s.server = server

	handler := lite.NewHandler(lite.HandlerOptions{
		Assets:       frontend.Dist(),
		Server:       server,
		Proxy:        lite.NewProxy(server, nil),
		Version:      version,
		OpenExternal: s.openExternal,
	})

	s.app = application.New(application.Options{
		Name:        "HANNAH Lite",
		Description: "HANNAH, your personal AI, in a lightweight Windows app",
		Assets:      application.AssetOptions{Handler: handler, DisableLogging: true},
		SingleInstance: &application.SingleInstanceOptions{
			UniqueID: "com.hannah.companion.lite",
			// A second launch brings this window forward instead of opening another copy.
			OnSecondInstanceLaunch: func(application.SecondInstanceData) { s.show() },
		},
		Windows: application.WindowsOptions{
			// Cookies, storage and cache in %APPDATA%\HANNAH Lite\WebView2, wherever the exe is.
			WebviewUserDataPath: filepath.Join(dataDir, "WebView2"),
			// Closing the window only quits when "keep running in the tray" is off (handled below).
			DisableQuitOnLastWindowClosed: true,
		},
	})

	s.window = s.app.Window.NewWithOptions(application.WebviewWindowOptions{
		Name:             "main",
		Title:            "HANNAH",
		Width:            lite.DefaultWidth,
		Height:           lite.DefaultHeight,
		MinWidth:         lite.MinWidth,
		MinHeight:        lite.MinHeight,
		URL:              "/",
		Hidden:           true, // shown once its saved place is applied
		BackgroundColour: application.NewRGB(0xf8, 0xfa, 0xfc),
	})
	s.window.RegisterHook(events.Common.WindowClosing, func(event *application.WindowEvent) {
		s.rememberWindow()
		if s.isQuitting() {
			return
		}
		event.Cancel()
		if s.closeToTray() {
			s.window.Hide()
			return
		}
		s.quit()
	})

	s.app.Event.OnApplicationEvent(events.Common.ApplicationStarted, func(*application.ApplicationEvent) {
		s.placeWindow()
		if serverProblem != nil {
			s.app.Dialog.Warning().SetTitle("HANNAH Lite").SetMessage("The server address isn't usable (" + serverProblem.Error() + "). HANNAH Lite is using " + server.String() + " instead.").Show()
		}
	})

	s.buildTray()

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go lite.RunUpdateChecks(ctx, s.checkForUpdate, s.offerUpdate, lite.FirstCheckDelay, lite.CheckInterval)

	if err := s.app.Run(); err != nil {
		log.Fatal(err)
	}
}

func (s *shell) path(name string) string { return filepath.Join(s.dataDir, name) }

func (s *shell) isQuitting() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.quitting
}

func (s *shell) closeToTray() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.settings.CloseToTray
}

func (s *shell) saveSettings(change func(*lite.Settings)) {
	s.mu.Lock()
	change(&s.settings)
	settings := s.settings
	s.mu.Unlock()
	if err := lite.WriteJSON(s.path("settings.json"), settings); err != nil {
		log.Printf("settings.json not saved: %v", err)
	}
}

func (s *shell) quit() {
	s.mu.Lock()
	s.quitting = true
	s.mu.Unlock()
	s.rememberWindow()
	s.app.Quit()
}

func (s *shell) show() {
	if s.window.IsMinimised() {
		s.window.UnMinimise()
	}
	s.window.Show()
	s.window.Focus()
}

// placeWindow opens the window where it was last time, if that place is still on a screen.
func (s *shell) placeWindow() {
	var screens []lite.Rect
	for _, screen := range s.app.Screen.GetAll() {
		area := screen.WorkArea
		screens = append(screens, lite.Rect{X: area.X, Y: area.Y, Width: area.Width, Height: area.Height})
	}
	state, ok := lite.Restore(s.saved, screens)
	if ok {
		s.window.SetBounds(application.Rect{X: state.X, Y: state.Y, Width: state.Width, Height: state.Height})
	} else {
		s.window.SetSize(state.Width, state.Height)
		s.window.Center()
	}
	s.window.Show()
	if state.Maximised {
		s.window.Maximise()
	}
	s.window.Focus()
}

// rememberWindow saves the window's size and place. A maximised or minimised
// window keeps the last normal size, so restoring it later looks right.
func (s *shell) rememberWindow() {
	if s.window == nil || s.window.IsMinimised() {
		return
	}
	state := lite.WindowState{}
	s.mu.Lock()
	if s.saved != nil {
		state = *s.saved
	}
	s.mu.Unlock()
	state.Maximised = s.window.IsMaximised()
	if !state.Maximised {
		bounds := s.window.Bounds()
		if bounds.Width <= 0 || bounds.Height <= 0 {
			return
		}
		state.X, state.Y, state.Width, state.Height = bounds.X, bounds.Y, bounds.Width, bounds.Height
	}
	s.mu.Lock()
	s.saved = &state
	s.mu.Unlock()
	if err := lite.WriteJSON(s.path("window.json"), state); err != nil {
		log.Printf("window.json not saved: %v", err)
	}
}

func (s *shell) buildTray() {
	menu := s.app.Menu.New()
	menu.Add("Show HANNAH").OnClick(func(*application.Context) { s.show() })
	keep := menu.AddCheckbox("Keep running in the tray when closed", s.closeToTray())
	keep.OnClick(func(*application.Context) {
		checked := keep.Checked()
		s.saveSettings(func(settings *lite.Settings) { settings.CloseToTray = checked })
	})
	menu.Add("Check for updates").OnClick(func(*application.Context) { go s.checkNow() })
	menu.AddSeparator()
	menu.Add("Quit HANNAH").OnClick(func(*application.Context) { s.quit() })

	tray := s.app.SystemTray.New()
	tray.SetTooltip("HANNAH")
	tray.SetMenu(menu)
	tray.OnClick(s.show)
	tray.OnDoubleClick(s.show)
}

func (s *shell) openExternal(target string) error {
	return s.app.Browser.OpenURL(target)
}

func (s *shell) checkForUpdate(ctx context.Context) (*lite.Release, error) {
	return lite.CheckForUpdate(ctx, nil, s.server, version)
}

// offerUpdate asks once per new version; "Later" skips that version. A
// version too old to run is also blocked by the page itself (its update
// screen), which opens the same download.
func (s *shell) offerUpdate(release *lite.Release) {
	s.mu.Lock()
	skipped := s.settings.SkippedVersion
	s.mu.Unlock()
	if !release.Required && skipped == release.Version {
		return
	}
	s.askToDownload(release)
}

func (s *shell) checkNow() {
	release, err := s.checkForUpdate(context.Background())
	switch {
	case errors.Is(err, lite.ErrNoUpdate):
		s.app.Dialog.Info().SetTitle("HANNAH Lite").SetMessage("HANNAH Lite " + version + " is the newest version.").Show()
	case err != nil:
		s.app.Dialog.Warning().SetTitle("HANNAH Lite").SetMessage("Couldn't check for updates. Check your internet connection and try again.").Show()
	default:
		s.askToDownload(release)
	}
}

func (s *shell) askToDownload(release *lite.Release) {
	message := "HANNAH Lite " + release.Version + " is available (you have " + version + "). Download it now? Run the new file when it finishes; your conversations and settings stay."
	if release.Required {
		message = "This version of HANNAH Lite is no longer supported. Download " + release.Version + " and run it to keep going."
	}
	dialog := s.app.Dialog.Question().SetTitle("Update HANNAH Lite").SetMessage(message)
	download := dialog.AddButton("Download")
	download.OnClick(func() { _ = s.openExternal(release.DownloadURL) })
	later := dialog.AddButton("Later")
	later.OnClick(func() {
		s.saveSettings(func(settings *lite.Settings) { settings.SkippedVersion = release.Version })
	})
	dialog.SetDefaultButton(download)
	dialog.SetCancelButton(later)
	dialog.Show()
}
