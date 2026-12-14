package lite

import (
	"os"
	"path/filepath"
	"testing"
)

func TestJSONRoundTripAndMissingFile(t *testing.T) {
	path := filepath.Join(t.TempDir(), "nested", "window.json")
	var missing WindowState
	if err := ReadJSON(path, &missing); err != nil || missing != (WindowState{}) {
		t.Fatalf("missing file: got %+v, %v", missing, err)
	}
	want := WindowState{X: 10, Y: 20, Width: 1000, Height: 700, Maximised: true}
	if err := WriteJSON(path, want); err != nil {
		t.Fatal(err)
	}
	var got WindowState
	if err := ReadJSON(path, &got); err != nil || got != want {
		t.Fatalf("got %+v, %v; want %+v", got, err, want)
	}
	entries, _ := os.ReadDir(filepath.Dir(path))
	if len(entries) != 1 {
		t.Fatalf("temporary files left behind: %v", entries)
	}
}

func TestRestore(t *testing.T) {
	screens := []Rect{{X: 0, Y: 0, Width: 1920, Height: 1040}, {X: 1920, Y: 0, Width: 1280, Height: 1000}}
	cases := []struct {
		name   string
		saved  *WindowState
		want   WindowState
		placed bool
	}{
		{"nothing saved", nil, WindowState{Width: DefaultWidth, Height: DefaultHeight}, false},
		{"on the first screen", &WindowState{X: 100, Y: 50, Width: 1200, Height: 800}, WindowState{X: 100, Y: 50, Width: 1200, Height: 800}, true},
		{"on the second screen", &WindowState{X: 2000, Y: 10, Width: 1000, Height: 700}, WindowState{X: 2000, Y: 10, Width: 1000, Height: 700}, true},
		{"below the minimum", &WindowState{X: 0, Y: 0, Width: 300, Height: 200}, WindowState{Width: MinWidth, Height: MinHeight}, true},
		{"monitor unplugged", &WindowState{X: 5000, Y: 100, Width: 1000, Height: 700}, WindowState{Width: 1000, Height: 700}, false},
		{"title bar above the screen", &WindowState{X: 100, Y: -500, Width: 1000, Height: 700}, WindowState{Width: 1000, Height: 700}, false},
		{"bigger than its screen", &WindowState{X: 1920, Y: 0, Width: 2500, Height: 1600}, WindowState{X: 1920, Width: 1280, Height: 1000}, true},
		{"maximised", &WindowState{X: 0, Y: 0, Width: 1000, Height: 700, Maximised: true}, WindowState{Width: 1000, Height: 700, Maximised: true}, true},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			got, placed := Restore(c.saved, screens)
			if got != c.want || placed != c.placed {
				t.Fatalf("got %+v placed=%v; want %+v placed=%v", got, placed, c.want, c.placed)
			}
		})
	}
}

func TestResolveServerURL(t *testing.T) {
	got, err := ResolveServerURL("", "", "")
	if err != nil || got.String() != DefaultServerURL {
		t.Fatalf("default: %v %v", got, err)
	}
	got, err = ResolveServerURL(" https://example.com/ ", "https://configured.example", "")
	if err != nil || got.String() != "https://example.com" {
		t.Fatalf("env wins: %v %v", got, err)
	}
	got, err = ResolveServerURL("", "https://configured.example", "https://build.example")
	if err != nil || got.String() != "https://configured.example" {
		t.Fatalf("settings win over the build default: %v %v", got, err)
	}
	got, err = ResolveServerURL("", "", "https://build.example")
	if err != nil || got.String() != "https://build.example" {
		t.Fatalf("build default: %v %v", got, err)
	}
	if got, err = ResolveServerURL("http://localhost:3001", "", ""); err != nil || got.String() != "http://localhost:3001" {
		t.Fatalf("local development server: %v %v", got, err)
	}
	for _, bad := range []string{"http://example.com", "ftp://example.com", "https://user:pw@example.com", "https://example.com/api", "example.com", "https://"} {
		if _, err := ResolveServerURL(bad, "", ""); err == nil {
			t.Errorf("%q was accepted", bad)
		}
	}
}
