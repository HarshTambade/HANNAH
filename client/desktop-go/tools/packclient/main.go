// Command packclient packs the built web client (client/dist) into
// frontend/dist/client.zip, which the exe embeds and serves straight from the
// zip (archive/zip is an fs.FS), so the client takes a third of its size.
//
// It leaves out source maps and the large optional files (Remote): the shell
// fetches those from the HANNAH website when the page first asks for them.
//
//	go run ./tools/packclient -src ../dist -out frontend/dist/client.zip
package main

import (
	"archive/zip"
	"compress/flate"
	"flag"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path"
	"regexp"
	"strings"
)

// Remote are the files (paths under client/dist) that stay on the website: the
// 3D avatar models and wake-word worker, the Draco decoder and the in-browser
// model worker, about 30 MB the page loads only when those features are used.
var Remote = []*regexp.Regexp{
	regexp.MustCompile(`^models(/|$)`),
	regexp.MustCompile(`^draco(/|$)`),
	regexp.MustCompile(`^assets/webllm\.worker-[^/]+\.js$`),
}

// Already-compressed formats are stored as they are.
var stored = map[string]bool{".png": true, ".jpg": true, ".jpeg": true, ".webp": true, ".gif": true, ".woff": true, ".woff2": true, ".glb": true, ".mp3": true, ".mp4": true, ".zip": true, ".gz": true, ".br": true}

func main() {
	src := flag.String("src", "../dist", "the built client")
	out := flag.String("out", "frontend/dist/client.zip", "the zip to write")
	flag.Parse()
	count, err := pack(os.DirFS(*src), *out)
	if err != nil {
		fmt.Fprintln(os.Stderr, "packclient:", err)
		os.Exit(1)
	}
	fmt.Printf("packed %d files into %s\n", count, *out)
}

// Included reports whether a client file goes into the exe.
func Included(name string) bool {
	if strings.HasSuffix(name, ".map") {
		return false
	}
	for _, pattern := range Remote {
		if pattern.MatchString(name) {
			return false
		}
	}
	return true
}

func pack(src fs.FS, out string) (int, error) {
	if _, err := fs.Stat(src, "index.html"); err != nil {
		return 0, fmt.Errorf("no index.html in the client build: %w", err)
	}
	file, err := os.Create(out)
	if err != nil {
		return 0, err
	}
	archive := zip.NewWriter(file)
	archive.RegisterCompressor(zip.Deflate, func(w io.Writer) (io.WriteCloser, error) {
		return flate.NewWriter(w, flate.BestCompression)
	})
	count := 0
	walkErr := fs.WalkDir(src, ".", func(name string, entry fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if name == "." {
			return nil
		}
		if !Included(name) {
			if entry.IsDir() {
				return fs.SkipDir
			}
			return nil
		}
		if entry.IsDir() {
			return nil
		}
		method := zip.Deflate
		if stored[strings.ToLower(path.Ext(name))] {
			method = zip.Store
		}
		// No modification times: the same client always makes the same zip.
		w, err := archive.CreateHeader(&zip.FileHeader{Name: name, Method: method})
		if err != nil {
			return err
		}
		data, err := fs.ReadFile(src, name)
		if err != nil {
			return err
		}
		if _, err := w.Write(data); err != nil {
			return err
		}
		count++
		return nil
	})
	if err := archive.Close(); err != nil && walkErr == nil {
		walkErr = err
	}
	if err := file.Close(); err != nil && walkErr == nil {
		walkErr = err
	}
	if walkErr != nil {
		os.Remove(out)
	}
	return count, walkErr
}
