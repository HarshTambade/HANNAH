package main

import (
	"archive/zip"
	"io/fs"
	"path/filepath"
	"sort"
	"testing"
	"testing/fstest"
)

func TestIncluded(t *testing.T) {
	for _, name := range []string{"index.html", "assets/main-abc.js", "assets/vendor-three-x.js", "icon.svg", "chat/index.html", "modelsnot/x"} {
		if !Included(name) {
			t.Errorf("%s should be in the exe", name)
		}
	}
	for _, name := range []string{"models", "models/avatar.glb", "models/wake/vosk-a.js", "draco/draco_decoder.wasm", "assets/webllm.worker-abc.js", "assets/main-abc.js.map"} {
		if Included(name) {
			t.Errorf("%s should stay on the website", name)
		}
	}
}

func TestPack(t *testing.T) {
	src := fstest.MapFS{
		"index.html":                  {Data: []byte("<!doctype html>")},
		"assets/main-abc.js":          {Data: []byte("console.log(1)")},
		"assets/main-abc.js.map":      {Data: []byte("{}")},
		"icon-192.png":                {Data: []byte("png")},
		"models/avatar.draco.glb":     {Data: []byte("glb")},
		"draco/gltf/draco_decoder.js": {Data: []byte("x")},
	}
	out := filepath.Join(t.TempDir(), "client.zip")
	count, err := pack(src, out)
	if err != nil || count != 3 {
		t.Fatalf("packed %d: %v", count, err)
	}
	archive, err := zip.OpenReader(out)
	if err != nil {
		t.Fatal(err)
	}
	defer archive.Close()
	var names []string
	for _, file := range archive.File {
		names = append(names, file.Name)
		if file.Name == "icon-192.png" && file.Method != zip.Store {
			t.Error("a PNG was compressed again")
		}
	}
	sort.Strings(names)
	if want := []string{"assets/main-abc.js", "icon-192.png", "index.html"}; len(names) != 3 || names[0] != want[0] || names[1] != want[1] || names[2] != want[2] {
		t.Fatalf("zip holds %v", names)
	}
	// The exe serves straight from the zip as an fs.FS.
	if data, err := fs.ReadFile(archive, "assets/main-abc.js"); err != nil || string(data) != "console.log(1)" {
		t.Fatalf("%q %v", data, err)
	}
}

func TestPackNeedsAClientBuild(t *testing.T) {
	if _, err := pack(fstest.MapFS{"x.js": {}}, filepath.Join(t.TempDir(), "c.zip")); err == nil {
		t.Fatal("packed a folder without index.html")
	}
}
