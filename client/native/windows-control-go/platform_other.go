//go:build !windows

package main

// Off Windows there is no UI Automation: every command answers that the helper runs on Windows
// only. This file keeps `go build`, `go vet` and `go test` working on macOS and Linux.

func openSystem() (System, error) { return nil, errWindowsOnly }
