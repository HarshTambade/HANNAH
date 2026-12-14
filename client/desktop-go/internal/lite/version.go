package lite

import (
	"regexp"
	"strconv"
	"strings"
)

var versionPattern = regexp.MustCompile(`^v?\d+(\.\d+){0,3}(-[0-9A-Za-z.-]+)?$`)

// CompareVersions compares dotted versions numerically (1.10.0 > 1.9.3); a
// pre-release suffix sorts before its release. It matches compareVersions in
// client/src/services/AppUpdates.ts so the shell and the page agree.
func CompareVersions(a, b string) int {
	leftParts, leftPre := splitVersion(a)
	rightParts, rightPre := splitVersion(b)
	for i := 0; i < max(len(leftParts), len(rightParts)); i++ {
		var l, r int
		if i < len(leftParts) {
			l = leftParts[i]
		}
		if i < len(rightParts) {
			r = rightParts[i]
		}
		if l != r {
			if l > r {
				return 1
			}
			return -1
		}
	}
	switch {
	case leftPre == rightPre:
		return 0
	case leftPre == "":
		return 1
	case rightPre == "":
		return -1
	case leftPre > rightPre:
		return 1
	default:
		return -1
	}
}

func splitVersion(value string) ([]int, string) {
	value = strings.TrimPrefix(strings.TrimPrefix(strings.TrimSpace(value), "v"), "V")
	core, pre, _ := strings.Cut(value, "-")
	fields := strings.Split(core, ".")
	parts := make([]int, len(fields))
	for i, field := range fields {
		parts[i], _ = strconv.Atoi(field)
	}
	return parts, pre
}

// IsReleaseVersion is true for a real release version: not empty, "dev" or a 0.0.0 placeholder.
func IsReleaseVersion(value string) bool {
	value = strings.TrimSpace(value)
	return versionPattern.MatchString(value) && CompareVersions(value, "0.0.1") >= 0
}
