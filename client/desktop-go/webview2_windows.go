//go:build windows

package main

import (
	"golang.org/x/sys/windows"
	"golang.org/x/sys/windows/registry"
)

// The WebView2 Runtime's client ID, and Microsoft's Evergreen bootstrapper download.
// https://learn.microsoft.com/microsoft-edge/webview2/concepts/distribution#detect-if-a-webview2-runtime-is-already-installed
const (
	webView2ClientKey    = `Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}`
	webView2Bootstrapper = "https://go.microsoft.com/fwlink/p/?LinkId=2124703"
)

// webView2Installed checks the registry places Microsoft documents for a
// per-machine or per-user WebView2 Runtime.
func webView2Installed() bool {
	places := []struct {
		root registry.Key
		path string
	}{
		{registry.LOCAL_MACHINE, `SOFTWARE\WOW6432Node\` + webView2ClientKey},
		{registry.LOCAL_MACHINE, `SOFTWARE\` + webView2ClientKey},
		{registry.CURRENT_USER, `Software\` + webView2ClientKey},
	}
	for _, place := range places {
		key, err := registry.OpenKey(place.root, place.path, registry.QUERY_VALUE)
		if err != nil {
			continue
		}
		version, _, err := key.GetStringValue("pv")
		key.Close()
		if err == nil && version != "" && version != "0.0.0.0" {
			return true
		}
	}
	return false
}

// requireWebView2 explains a missing WebView2 Runtime instead of failing
// silently, and offers Microsoft's installer. It returns false when HANNAH Lite can't run.
func requireWebView2() bool {
	if webView2Installed() {
		return true
	}
	text, _ := windows.UTF16PtrFromString("HANNAH Lite needs the Microsoft Edge WebView2 Runtime, which isn't installed on this PC.\n\nChoose OK to download it from Microsoft, install it, then start HANNAH Lite again.")
	title, _ := windows.UTF16PtrFromString("HANNAH Lite")
	answer, _ := windows.MessageBox(0, text, title, windows.MB_OKCANCEL|windows.MB_ICONWARNING)
	if answer == 1 { // IDOK
		verb, _ := windows.UTF16PtrFromString("open")
		target, _ := windows.UTF16PtrFromString(webView2Bootstrapper)
		_ = windows.ShellExecute(0, verb, target, nil, nil, windows.SW_SHOWNORMAL)
	}
	return false
}
