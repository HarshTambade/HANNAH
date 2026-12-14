package main

import (
	"bytes"
	"hash/fnv"
	"reflect"
	"strconv"
	"testing"
	"unsafe"
)

func TestJSONIsASCIIWithTheSameEscapesAsThePowerShellHelper(t *testing.T) {
	got := encodeJSON(NewObj().Set("text", "caf\u00e9 \u201cq\u201d \U0001F600 \"\\\n\r\t\x01\x7f").Set("n", 3).Set("x", 960.0).Set("y", 540.5).Set("none", nil).Set("list", []string{"a"}))
	want := `{"text":"caf\u00e9 \u201cq\u201d \ud83d\ude00 \"\\\n\r\t\u0001\u007f","n":3,"x":960,"y":540.5,"none":null,"list":["a"]}`
	if got != want {
		t.Fatalf("got  %s\nwant %s", got, want)
	}
	o := NewObj().Set("a", 1).Set("b", 2).Set("a", 3)
	if encodeJSON(o) != `{"a":3,"b":2}` {
		t.Fatal("setting a key again keeps its place")
	}
}

func TestNumbersAreWrittenAsDotNetWritesThem(t *testing.T) {
	sum := 0.1
	sum += 0.2
	cases := map[float64][2]string{ // R, G
		0:            {"0", "0"},
		500:          {"500", "500"},
		-12.25:       {"-12.25", "-12.25"},
		sum:          {"0.30000000000000004", "0.3"},
		1e15:         {"1E+15", "1E+15"},
		1e-7:         {"1E-07", "1E-07"},
		0.0001:       {"0.0001", "0.0001"},
		123456789012: {"123456789012", "123456789012"},
	}
	for value, want := range cases {
		if got := formatRoundTrip(value); got != want[0] {
			t.Errorf("R %v: %s, want %s", value, got, want[0])
		}
		if got := formatGeneral(value); got != want[1] {
			t.Errorf("G %v: %s, want %s", value, got, want[1])
		}
	}
}

func TestOptionsAreReadAsThePowerShellHelperReadsThem(t *testing.T) {
	in, err := parseOptions([]byte(`{"pid": 4242.9, "text": "hi", "flag": true, "n": "5", "big": 1e20, "list": [1]}`))
	if err != nil {
		t.Fatal(err)
	}
	if v, ok := in.Number("pid"); !ok || v != 4242.9 {
		t.Fatalf("pid %v", v)
	}
	if in.Integer("pid", 0) != 4242 || in.Integer("missing", 7) != 7 || in.Integer("n", 9) != 9 || in.Integer("big", 0) != -2147483648 {
		t.Fatal("Integer truncates like C#'s (int) cast; strings aren't numbers")
	}
	if _, ok := in.Number("flag"); ok {
		t.Fatal("a bool isn't a number")
	}
	if _, ok := in.Text("pid"); ok {
		t.Fatal("a number isn't text")
	}
	if text, ok := in.Text("text"); !ok || text != "hi" {
		t.Fatal("text")
	}
	for _, bad := range []string{"[]", "1", `"x"`, "{", `{"a":1} {"b":2}`, "null"} {
		if _, err := parseOptions([]byte(bad)); err == nil || err.(*HelperError).Code != "BAD_INPUT" {
			t.Fatalf("%s: %v", bad, err)
		}
	}
	if options, err := parseOptions([]byte("  \n")); err != nil || len(options) != 0 {
		t.Fatal("no options are an empty object")
	}
}

func TestClip(t *testing.T) {
	if _, ok := clip(" \x00 \t", 10); ok {
		t.Fatal("nothing left")
	}
	if got, _ := clip("  hello\x00 ", 10); got != "hello" {
		t.Fatal(got)
	}
	if got, _ := clip("abcdef", 3); got != "abc\u2026" {
		t.Fatal(got)
	}
	// Lengths count UTF-16 units, as C# does.
	if got, _ := clip("\U0001F600\U0001F600x", 4); got != "\U0001F600\U0001F600\u2026" {
		t.Fatal(got)
	}
}

func TestFingerprintIsFNV1aOverThePartsEachEndedBy0x1f(t *testing.T) {
	parts := []string{"0.1|Button|Apply||True", "caf\u00e9", ""}
	hash := fnv.New64a()
	for _, part := range parts {
		hash.Write([]byte(part))
		hash.Write([]byte{0x1f})
	}
	if got, want := fingerprint(parts), strconv.FormatUint(hash.Sum64(), 16); got != want {
		t.Fatalf("got %s want %s", got, want)
	}
}

func TestControlTypeNames(t *testing.T) {
	for id, want := range map[int]string{50000: "Button", 50004: "Edit", 50020: "Text", 50030: "Document", 50032: "Window", 50033: "Pane", 50038: "Separator", 50039: "", 49999: "", 0: ""} {
		if got := controlTypeName(id); got != want {
			t.Errorf("%d: %q, want %q", id, got, want)
		}
	}
}

func TestErrorWords(t *testing.T) {
	for text, want := range map[string]bool{
		"Error: disk full": true, "3 errors": true, "Access denied": true, "can't open": true, "Not Found": true,
		"terrorism": false, "errorless": false, "warnings": false, "erroré": false, "éerror": false, "x_error": false, "(failed)": true, "": false,
	} {
		if got := hasErrorWord(text); got != want {
			t.Errorf("%q: %v, want %v", text, got, want)
		}
	}
}

func TestElementPaths(t *testing.T) {
	if got, err := parseElementPath("0.3.12"); err != nil || !reflect.DeepEqual(got, []int{0, 3, 12}) {
		t.Fatal(got, err)
	}
	for _, bad := range []string{"", "0.", ".1", "0..1", "a", "-1", "+1", " 1", "1.2x", "99999999999"} {
		if _, err := parseElementPath(bad); err == nil {
			t.Errorf("%q was accepted", bad)
		}
	}
}

func TestProcessNames(t *testing.T) {
	for in, want := range map[string]string{"notepad.exe": "notepad", "C:\\Windows\\regedit.EXE": "regedit", "app.com": "app.com", "[System Process]": "[System Process]", "a.b.exe": "a.b"} {
		if got := shortProcessName(in); got != want {
			t.Errorf("%q: %q, want %q", in, got, want)
		}
	}
}

func TestKeyNames(t *testing.T) {
	for name, want := range map[string]uint16{"return": 0x0D, "delete": 0x08, "forwarddelete": 0x2E, "a": 'A', "z": 'Z', "0": '0', "f12": 0x7B, "\\": 0xDC} {
		if got, err := keyCode(name); err != nil || got != want {
			t.Errorf("%q: %#x %v", name, got, err)
		}
	}
	for _, name := range []string{"", "ab", "é", "f13"} {
		if _, err := keyCode(name); err == nil {
			t.Errorf("%q accepted", name)
		}
	}
	for name, want := range map[string]uint16{"CTRL": 0x11, "control": 0x11, "Option": 0x12, "super": 0x5B, "shift": 0x10} {
		if got, err := modifierKey(name); err != nil || got != want {
			t.Errorf("%q: %#x %v", name, got, err)
		}
	}
	for _, name := range []string{"cmd", "Command", "meta"} {
		if _, err := modifierKey(name); err == nil || err.(*HelperError).Code != "BAD_INPUT" {
			t.Errorf("%q accepted", name)
		}
	}
}

func TestTypingPlan(t *testing.T) {
	chunks := planTyping("abcdefghijklmnopqr\r\n")
	if len(chunks) != 2 || len(chunks[0].Inputs) != 32 || chunks[0].Typed != 16 || chunks[1].Typed != 19 || len(chunks[1].Inputs) != 6 {
		t.Fatalf("%+v", chunks)
	}
	if last := chunks[1].Inputs[5]; last.Vk != 0x0D || last.Flags != keyUp {
		t.Fatalf("CR LF is one Return: %+v", last)
	}
	if lone := planTyping("\r"); len(lone) != 1 || lone[0].Inputs[0].Vk != 0x0D {
		t.Fatal("a lone CR is a Return")
	}
}

func TestAbsolutePoints(t *testing.T) {
	screen := Screen{Left: -1920, Top: 0, Width: 3840, Height: 1080}
	if x, y := absolutePoint(screen, -1920, 0); x != 0 || y != 0 {
		t.Fatal(x, y)
	}
	if x, y := absolutePoint(screen, 1919, 1079); x != 65535 || y != 65535 {
		t.Fatal(x, y)
	}
	// C#'s Math.Round rounds halves to even.
	if x, _ := absolutePoint(Screen{Width: 65536, Height: 1}, 2.5, 0); x != 2 {
		t.Fatal(x)
	}
	if !onScreen(screen, -1921, 1081) || onScreen(screen, -1922, 0) || onScreen(screen, 0, 1082) {
		t.Fatal("a pixel of slack around the screen")
	}
}

// SendInput's INPUT is 40 bytes on 64-bit Windows; the raw structs in desktop_windows.go mirror
// these field types.
func TestInputLayout(t *testing.T) {
	type mouse struct {
		dx, dy                 int32
		mouseData, flags, time uint32
		extraInfo              uintptr
	}
	type input struct {
		kind uint32
		_    uint32
		mi   mouse
	}
	if unsafe.Sizeof(uintptr(0)) == 8 && unsafe.Sizeof(input{}) != 40 {
		t.Fatalf("INPUT is %d bytes", unsafe.Sizeof(input{}))
	}
}

func TestCommandLine(t *testing.T) {
	var out bytes.Buffer
	if code := cli(nil, nil, &out, nil); code != 1 || !bytes.Contains(out.Bytes(), []byte(`"code":"USAGE"`)) {
		t.Fatalf("%d %s", code, out.String())
	}
	s, _ := newDesktop()
	open := func() (System, error) { return s, nil }
	out.Reset()
	if code := cli([]string{"status"}, bytes.NewBufferString(`{"timeoutMs": 5000}`), &out, open); code != 0 || !bytes.HasPrefix(out.Bytes(), []byte(`{"ok":true,"helper":"go","platform":"win32"`)) {
		t.Fatalf("%d %s", code, out.String())
	}
	out.Reset()
	if code := cli([]string{"key", `{"key": "s", "modifiers": ["cmd"]}`}, nil, &out, open); code != 1 || !bytes.Contains(out.Bytes(), []byte(`"code":"BAD_INPUT"`)) {
		t.Fatalf("%d %s", code, out.String())
	}
	out.Reset()
	if code := cli([]string{"status"}, bytes.NewBufferString(""), &out, openSystem); code != 1 && code != 0 {
		t.Fatalf("%d %s", code, out.String())
	}
}
