package lite

import "testing"

func TestCompareVersions(t *testing.T) {
	cases := []struct {
		a, b string
		want int
	}{
		{"1.10.0", "1.9.3", 1},
		{"1.9.0", "1.9.0", 0},
		{"v1.9.0", "1.9", 0},
		{"1.9.0", "1.9.1", -1},
		{"2.0.0-beta.1", "2.0.0", -1},
		{"2.0.0", "2.0.0-beta.1", 1},
		{"2.0.0-beta.2", "2.0.0-beta.1", 1},
		{"1.9.0-rc", "1.8.9", 1},
	}
	for _, c := range cases {
		if got := CompareVersions(c.a, c.b); got != c.want {
			t.Errorf("CompareVersions(%q, %q) = %d, want %d", c.a, c.b, got, c.want)
		}
	}
}

func TestIsReleaseVersion(t *testing.T) {
	for _, value := range []string{"1.9.0", "v2.0.0", "0.0.1", "1.2.3-beta.1"} {
		if !IsReleaseVersion(value) {
			t.Errorf("%q should be a release version", value)
		}
	}
	for _, value := range []string{"", "dev", "0.0.0", "1.2.3.4.5", "latest"} {
		if IsReleaseVersion(value) {
			t.Errorf("%q should not be a release version", value)
		}
	}
}
