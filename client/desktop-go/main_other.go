//go:build !windows

package main

import (
	"fmt"
	"os"
)

// HANNAH Lite is a Windows app; elsewhere use the website or the full desktop app.
func main() {
	fmt.Fprintln(os.Stderr, "HANNAH Lite runs on Windows. Build it with GOOS=windows (npm run desktop:lite in client/).")
	os.Exit(1)
}
