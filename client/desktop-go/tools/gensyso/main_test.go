package main

import (
	"os"
	"path/filepath"
	"testing"
)

func TestFileVersion(t *testing.T) {
	for in, want := range map[string]string{"1.9.0": "1.9.0.0", "v2.0.1-beta.3": "2.0.1.0", "1.2.3.4": "1.2.3.4", "dev": "0.0.0.0", "99999.1": "0.1.0.0"} {
		if got := fileVersion(in); got != want {
			t.Errorf("fileVersion(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestWritesResourcesFromTheAppIcon(t *testing.T) {
	out := filepath.Join(t.TempDir(), "rsrc.syso")
	if err := run("../../../electron-assets/icons/icon.ico", "1.9.0", out, "amd64"); err != nil {
		t.Fatal(err)
	}
	if info, err := os.Stat(out); err != nil || info.Size() < 10_000 {
		t.Fatalf("syso: %v %v", info, err)
	}
	if err := run("../../../electron-assets/icons/icon.ico", "1.9.0", out, "386"); err == nil {
		t.Fatal("an unsupported arch was accepted")
	}
}
