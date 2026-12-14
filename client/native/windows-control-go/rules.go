package main

// Pure pieces of the helper: text clipping, element paths, the observation fingerprint, control
// type names, key names, the keystrokes for typed text, and pointer coordinates. Each is the
// PowerShell helper's, so the two answer the same; they run (and are tested) on any OS.

import (
	"math"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"unicode"
	"unicode/utf16"
	"unicode/utf8"
)

// utf16Len is a string's length as C# counts it (UTF-16 code units).
func utf16Len(s string) int { return len(utf16.Encode([]rune(s))) }

// utf16Prefix is C#'s s.Substring(0, n).
func utf16Prefix(s string, n int) string {
	units := utf16.Encode([]rune(s))
	if n >= len(units) {
		return s
	}
	return string(utf16.Decode(units[:n]))
}

// clip is the PowerShell helper's Clip: no NULs, trimmed, at most limit characters (then an
// ellipsis); absent when nothing is left.
func clip(value string, limit int) (string, bool) {
	text := strings.TrimFunc(strings.ReplaceAll(value, "\x00", ""), unicode.IsSpace)
	if text == "" {
		return "", false
	}
	if utf16Len(text) > limit {
		return utf16Prefix(text, limit) + "…", true
	}
	return text, true
}

// csBool is how C# writes a bool into a string ("True", "False").
func csBool(v bool) string {
	if v {
		return "True"
	}
	return "False"
}

// fingerprint is FNV-1a 64 over the parts, each followed by 0x1f: the same as the macOS, Linux and
// PowerShell helpers'.
func fingerprint(parts []string) string {
	hash := uint64(0xcbf29ce484222325)
	for _, part := range parts {
		for _, b := range []byte(part) {
			hash ^= uint64(b)
			hash *= 0x100000001b3
		}
		hash ^= 0x1f
		hash *= 0x100000001b3
	}
	return strconv.FormatUint(hash, 16)
}

// controlTypeNames: UI Automation control type ids and the names .NET's ControlType gives them
// (ControlType.Button -> "Button"). .NET Framework knows 50000-50038; a newer id has no
// ControlType there, so the PowerShell helper reports it as "", and so does this one.
var controlTypeNames = []string{
	"Button", "Calendar", "CheckBox", "ComboBox", "Edit", "Hyperlink", "Image", "ListItem", "List", "Menu",
	"MenuBar", "MenuItem", "ProgressBar", "RadioButton", "ScrollBar", "Slider", "Spinner", "StatusBar", "Tab", "TabItem",
	"Text", "ToolBar", "ToolTip", "Tree", "TreeItem", "Custom", "Group", "Thumb", "DataGrid", "DataItem",
	"Document", "SplitButton", "Window", "Pane", "Header", "HeaderItem", "Table", "TitleBar", "Separator",
}

func controlTypeName(id int) string {
	if id < 50000 || id-50000 >= len(controlTypeNames) {
		return ""
	}
	return controlTypeNames[id-50000]
}

var (
	inputRoles       = []string{"Edit", "Document", "ComboBox", "CheckBox", "RadioButton", "Slider", "Spinner"}
	textRoles        = []string{"Text", "Document", "Edit", "DataItem", "Header"}
	interestingRoles = []string{"Window", "Table", "DataGrid", "Document", "Header"}
)

func contains(list []string, value string) bool {
	for _, item := range list {
		if item == value {
			return true
		}
	}
	return false
}

// errorWords is the PowerShell helper's ERROR_WORDS without its \b: .NET's \b is a Unicode word
// boundary and Go's is ASCII-only, so hasErrorWord checks the boundaries itself. Longer
// alternatives come first so "errors" isn't cut short at "error".
var errorWords = regexp.MustCompile(`(?i)(errors|error|failed|failure|exception|fatal|cannot|can't|couldn't|unable|denied|invalid|not found|warning)`)

func isWordRune(r rune) bool {
	return unicode.IsLetter(r) || unicode.IsDigit(r) || unicode.Is(unicode.Mn, r) || unicode.Is(unicode.Pc, r) || r == '_'
}

func hasErrorWord(text string) bool {
	from := 0
	for from < len(text) {
		loc := errorWords.FindStringIndex(text[from:])
		if loc == nil {
			return false
		}
		start, end := from+loc[0], from+loc[1]
		previous, _ := utf8.DecodeLastRuneInString(text[:start])
		next, _ := utf8.DecodeRuneInString(text[end:])
		if (start == 0 || !isWordRune(previous)) && (end == len(text) || !isWordRune(next)) {
			return true
		}
		_, size := utf8.DecodeRuneInString(text[start:])
		from = start + size
	}
	return false
}

// parseElementPath reads an element path ("0.3.1"): digits only between the dots.
func parseElementPath(text string) ([]int, error) {
	pieces := strings.Split(text, ".")
	indexes := make([]int, 0, len(pieces))
	for _, piece := range pieces {
		if piece == "" || strings.TrimLeft(piece, "0123456789") != "" {
			return nil, fail("BAD_INPUT", "An element path looks like 0.3.1.")
		}
		value, err := strconv.ParseInt(piece, 10, 32)
		if err != nil {
			return nil, fail("BAD_INPUT", "An element path looks like 0.3.1.")
		}
		indexes = append(indexes, int(value))
	}
	if len(indexes) == 0 {
		return nil, fail("BAD_INPUT", "An element path looks like 0.3.1.")
	}
	return indexes, nil
}

// shortProcessName is .NET's Process.ProcessName from an image name: no folder, and no ".exe"
// (other extensions stay).
func shortProcessName(name string) string {
	if slash := strings.LastIndexByte(name, '\\'); slash >= 0 {
		name = name[slash+1:]
	}
	if dot := strings.LastIndexByte(name, '.'); dot >= 0 && strings.EqualFold(name[dot:], ".exe") {
		name = name[:dot]
	}
	return name
}

func sortedKeys(m map[string]any) []string {
	keys := make([]string, 0, len(m))
	for key := range m {
		keys = append(keys, key)
	}
	sort.Strings(keys)
	return keys
}

// ----- keyboard and mouse -----

// InputEvent is one SendInput INPUT: a key (Mouse false) or a mouse event.
type InputEvent struct {
	Mouse  bool
	Dx, Dy int32
	Data   uint32 // mouseData
	Vk     uint16
	Scan   uint16
	Flags  uint32
}

const (
	mouseMove        = 0x0001
	mouseLeftDown    = 0x0002
	mouseLeftUp      = 0x0004
	mouseRightDown   = 0x0008
	mouseRightUp     = 0x0010
	mouseWheel       = 0x0800
	mouseHWheel      = 0x1000
	mouseVirtualDesk = 0x4000
	mouseAbsolute    = 0x8000

	keyExtended = 0x0001
	keyUp       = 0x0002
	keyUnicode  = 0x0004
)

func keyInput(vk, scan uint16, flags uint32) InputEvent {
	return InputEvent{Vk: vk, Scan: scan, Flags: flags}
}

func mouseInput(dx, dy int32, data int32, flags uint32) InputEvent {
	return InputEvent{Mouse: true, Dx: dx, Dy: dy, Data: uint32(data), Flags: flags}
}

var keyCodes = map[string]uint16{
	"return": 0x0D, "enter": 0x0D, "tab": 0x09, "space": 0x20, "delete": 0x08, "backspace": 0x08,
	"escape": 0x1B, "esc": 0x1B, "forwarddelete": 0x2E, "insert": 0x2D,
	"home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
	"left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
	"f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74, "f6": 0x75,
	"f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
	";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF, "`": 0xC0,
	"[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE,
}

// Keys that need the extended flag, so they aren't read as the number pad's.
var extendedKeys = map[uint16]bool{0x2E: true, 0x2D: true, 0x24: true, 0x23: true, 0x21: true, 0x22: true, 0x25: true, 0x26: true, 0x27: true, 0x28: true, 0x5B: true}

// keyCode is the virtual key for a key name (already lowercased).
func keyCode(name string) (uint16, error) {
	if code, ok := keyCodes[name]; ok {
		return code, nil
	}
	if len(name) == 1 && ((name[0] >= 'a' && name[0] <= 'z') || (name[0] >= '0' && name[0] <= '9')) {
		return uint16(unicode.ToUpper(rune(name[0]))), nil
	}
	return 0, fail("BAD_INPUT", "Unknown key. Use a letter, digit, or return, tab, space, delete, escape, arrows, home, end, page up/down, f1-f12.")
}

// modifierKey is the virtual key for a modifier name. There's no Command key on Windows: it's
// refused rather than guessed.
func modifierKey(name string) (uint16, error) {
	switch strings.ToLower(name) {
	case "ctrl", "control":
		return 0x11, nil
	case "shift":
		return 0x10, nil
	case "alt", "option", "opt":
		return 0x12, nil
	case "win", "windows", "super":
		return 0x5B, nil
	case "cmd", "command", "meta":
		return 0, fail("BAD_INPUT", "There's no Command key on Windows: use ctrl for shortcuts (ctrl+s), or win for the Windows key.")
	default:
		return 0, fail("BAD_INPUT", "Unknown modifier "+name+". Use ctrl, shift, alt or win.")
	}
}

// virtualKey is a key press or release, with its scan code and the extended flag where needed.
func virtualKey(vk uint16, up bool, scan func(uint16) uint16) InputEvent {
	var flags uint32
	if up {
		flags = keyUp
	}
	if extendedKeys[vk] {
		flags |= keyExtended
	}
	return keyInput(vk, scan(vk), flags)
}

// TypeChunk is a batch of keystrokes for typed text. Typed counts characters up to the end of this
// chunk (a CR LF pair is one Return, counted once).
type TypeChunk struct {
	Inputs []InputEvent
	Typed  int
}

// planTyping splits text into the PowerShell helper's batches of at most 16 characters: Return for
// a line break (CR LF, CR or LF), Tab for a tab, and Unicode key events (UTF-16 units) for the rest.
func planTyping(text string) []TypeChunk {
	units := utf16.Encode([]rune(text))
	var chunks []TypeChunk
	var chunk []InputEvent
	typed := 0
	for index, c := range units {
		if c == '\r' && index+1 < len(units) && units[index+1] == '\n' {
			continue
		}
		switch c {
		case '\n', '\r':
			chunk = append(chunk, keyInput(0x0D, 0, 0), keyInput(0x0D, 0, keyUp))
		case '\t':
			chunk = append(chunk, keyInput(0x09, 0, 0), keyInput(0x09, 0, keyUp))
		default:
			chunk = append(chunk, keyInput(0, c, keyUnicode), keyInput(0, c, keyUnicode|keyUp))
		}
		typed++
		if len(chunk) >= 32 || index == len(units)-1 {
			chunks = append(chunks, TypeChunk{Inputs: chunk, Typed: typed})
			chunk = nil
		}
	}
	return chunks
}

// Screen is the virtual screen (every monitor) in physical pixels.
type Screen struct{ Left, Top, Width, Height int }

// absolutePoint is a screen point in SendInput's absolute coordinates (0-65535 across the virtual
// screen), rounded as C#'s Math.Round does (to even).
func absolutePoint(screen Screen, x, y float64) (int32, int32) {
	dx := math.RoundToEven((x - float64(screen.Left)) * 65535.0 / float64(max(1, screen.Width-1)))
	dy := math.RoundToEven((y - float64(screen.Top)) * 65535.0 / float64(max(1, screen.Height-1)))
	return int32(csInt(dx)), int32(csInt(dy))
}

// onScreen allows a pixel of slack around the virtual screen, as the PowerShell helper does.
func onScreen(screen Screen, x, y float64) bool {
	return !(x < float64(screen.Left)-1 || x > float64(screen.Left+screen.Width)+1 || y < float64(screen.Top)-1 || y > float64(screen.Top+screen.Height)+1)
}
