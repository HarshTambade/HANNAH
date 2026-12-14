package frontend

import (
	"io/fs"
	"testing"
)

func TestDistIsAFileSystem(t *testing.T) {
	dist := Dist()
	if _, err := fs.Stat(dist, "index.html"); err == nil {
		data, err := fs.ReadFile(dist, "index.html")
		if err != nil || len(data) == 0 {
			t.Fatalf("index.html unreadable: %v", err)
		}
		return
	}
	// No client packed in (a fresh checkout): only the placeholder.
	if _, err := fs.Stat(dist, ".gitkeep"); err != nil {
		t.Fatalf("neither a client nor the placeholder: %v", err)
	}
}
