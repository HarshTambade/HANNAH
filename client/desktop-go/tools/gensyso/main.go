// Command gensyso writes the Windows resources of HANNAH Lite (icon, manifest,
// version information) as a .syso object that `go build` links into the exe.
// Pure Go (github.com/tc-hib/winres, the library the Wails CLI uses), so it
// runs on any OS:
//
//	go run ./tools/gensyso -icon ../electron-assets/icons/icon.ico -version 1.9.0 -out rsrc_windows_amd64.syso
package main

import (
	"flag"
	"fmt"
	"os"
	"strconv"
	"strings"

	"github.com/tc-hib/winres"
	"github.com/tc-hib/winres/version"
)

func main() {
	iconPath := flag.String("icon", "", "the .ico file")
	appVersion := flag.String("version", "0.0.0", "version, for example 1.9.0")
	out := flag.String("out", "rsrc_windows_amd64.syso", "output .syso file")
	arch := flag.String("arch", "amd64", "amd64 or arm64")
	flag.Parse()
	if err := run(*iconPath, *appVersion, *out, *arch); err != nil {
		fmt.Fprintln(os.Stderr, "gensyso:", err)
		os.Exit(1)
	}
}

func run(iconPath, appVersion, out, arch string) error {
	archs := map[string]winres.Arch{"amd64": winres.ArchAMD64, "arm64": winres.ArchARM64}
	target, ok := archs[arch]
	if !ok {
		return fmt.Errorf("unsupported arch %q", arch)
	}
	rs := winres.ResourceSet{}

	file, err := os.Open(iconPath)
	if err != nil {
		return err
	}
	icon, err := winres.LoadICO(file)
	file.Close()
	if err != nil {
		return fmt.Errorf("%s: %w", iconPath, err)
	}
	// Wails loads the window and tray icon from icon group 3 (the ID its own CLI uses).
	if err := rs.SetIcon(winres.ID(3), icon); err != nil {
		return err
	}

	rs.SetManifest(winres.AppManifest{
		Description:         "HANNAH Lite",
		Compatibility:       winres.Win10AndAbove,
		ExecutionLevel:      winres.AsInvoker,
		DPIAwareness:        winres.DPIPerMonitorV2,
		UseCommonControlsV6: true,
		LongPathAware:       true,
	})

	numeric := fileVersion(appVersion)
	info := version.Info{}
	info.SetFileVersion(numeric)
	info.SetProductVersion(numeric)
	for key, value := range map[string]string{
		version.ProductName:      "HANNAH Lite",
		version.FileDescription:  "HANNAH Lite",
		version.CompanyName:      "HANNAH contributors",
		version.OriginalFilename: "HANNAH-Windows-Lite.exe",
		version.InternalName:     "hannah-lite",
		version.ProductVersion:   appVersion,
		version.FileVersion:      appVersion,
		version.LegalCopyright:   "Copyright (c) Harsh Tambade and HANNAH contributors",
	} {
		if err := info.Set(version.LangDefault, key, value); err != nil {
			return err
		}
	}
	rs.SetVersionInfo(info)

	output, err := os.Create(out)
	if err != nil {
		return err
	}
	if err := rs.WriteObject(output, target); err != nil {
		output.Close()
		return err
	}
	return output.Close()
}

// fileVersion turns "1.9.0-beta.1" into "1.9.0.0" (Windows wants four numbers).
func fileVersion(value string) string {
	core, _, _ := strings.Cut(strings.TrimPrefix(value, "v"), "-")
	parts := strings.Split(core, ".")
	numbers := make([]string, 4)
	for i := range numbers {
		numbers[i] = "0"
		if i < len(parts) {
			if n, err := strconv.Atoi(parts[i]); err == nil && n >= 0 && n <= 65535 {
				numbers[i] = strconv.Itoa(n)
			}
		}
	}
	return strings.Join(numbers, ".")
}
