// Package frontend embeds the built web client. build.mjs packs client/dist
// into dist/client.zip here (tools/packclient; not committed) before building:
// go:embed can't reach files outside this module's folder, and the zip keeps
// the exe small.
package frontend

import (
	"archive/zip"
	"bytes"
	"embed"
	"io/fs"
)

//go:embed all:dist
var files embed.FS

// Dist is the built client, index.html at its root, served straight from the
// zip. Without a client build it's empty (the shell then shows a page saying so).
func Dist() fs.FS {
	data, err := files.ReadFile("dist/client.zip")
	if err != nil {
		dist, _ := fs.Sub(files, "dist")
		return dist
	}
	archive, err := zip.NewReader(bytes.NewReader(data), int64(len(data)))
	if err != nil {
		panic("the embedded client is damaged: " + err.Error())
	}
	return archive
}
