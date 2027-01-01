package danmaku

import "testing"

func TestSwapResolution(t *testing.T) {
	cases := []struct {
		in, want string
	}{
		{"1920x1080", "1080x1920"},
		{"1080x1920", "1920x1080"},
		{"1280x720", "720x1280"},
		{"2560x1440", "1440x2560"},
		{"", ""},
		{"abc", "abc"},
		{"1920", "1920"},
	}
	for _, c := range cases {
		if got := swapResolution(c.in); got != c.want {
			t.Errorf("swapResolution(%q) = %q, want %q", c.in, got, c.want)
		}
	}
}
