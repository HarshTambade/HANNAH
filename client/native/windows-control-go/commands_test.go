package main

import (
	"encoding/json"
	"errors"
	"reflect"
	"strings"
	"testing"
)

// run answers a request on the fake desktop and decodes the answer as the app would.
func run(t *testing.T, s *fakeSystem, command string, options string) map[string]any {
	t.Helper()
	answer := (&Engine{sys: s}).Handle(command, []byte(options))
	text := encodeJSON(answer)
	for _, c := range text {
		if c < 0x20 || c > 0x7e {
			t.Fatalf("the answer isn't printable ASCII: %q", text)
		}
	}
	var decoded map[string]any
	if err := json.Unmarshal([]byte(text), &decoded); err != nil {
		t.Fatalf("the answer isn't JSON: %v\n%s", err, text)
	}
	if s.open != 0 {
		t.Fatalf("a request didn't release what it fetched (%d open)", s.open)
	}
	return decoded
}

func wantFailure(t *testing.T, answer map[string]any, code, message string) {
	t.Helper()
	if answer["ok"] != false || answer["code"] != code {
		t.Fatalf("want %s, got %v", code, answer)
	}
	if message != "" && answer["error"] != message {
		t.Fatalf("want the message %q, got %q", message, answer["error"])
	}
}

func wantOK(t *testing.T, answer map[string]any) {
	t.Helper()
	if answer["ok"] != true {
		t.Fatalf("want ok, got %v", answer)
	}
}

func keysOf(t *testing.T, s *fakeSystem, command, options string) []string {
	t.Helper()
	return (&Engine{sys: s}).Handle(command, []byte(options)).Keys()
}

func TestStatusReportsTheAppInFront(t *testing.T) {
	s, _ := newDesktop()
	answer := run(t, s, "status", "")
	wantOK(t, answer)
	if got, want := keysOf(t, s, "status", ""), []string{"ok", "helper", "platform", "input", "screenRecording", "accessibility", "interactive", "frontmost"}; !reflect.DeepEqual(got, want) {
		t.Fatalf("status keys %v, want %v", got, want)
	}
	front := answer["frontmost"].(map[string]any)
	if answer["helper"] != "go" || answer["platform"] != "win32" || answer["accessibility"] != true || answer["interactive"] != true || answer["screenRecording"] != nil {
		t.Fatalf("status %v", answer)
	}
	if front["name"] != "Notepad" || front["bundleId"] != "notepad" || front["pid"] != 4242.0 || front["active"] != true || front["hidden"] != false {
		t.Fatalf("frontmost %v", front)
	}
	access := run(t, s, "request-access", "")
	if !reflect.DeepEqual(access, map[string]any{"ok": true, "accessibility": true}) {
		t.Fatalf("request-access %v", access)
	}
	// Nothing in front (the lock screen, or no interactive desktop).
	s.foreground = 0
	answer = run(t, s, "status", "")
	if answer["interactive"] != false || answer["frontmost"] != nil {
		t.Fatalf("status with nothing in front %v", answer)
	}
}

func TestWithoutUIAutomationStatusSaysWhyAndActionsRefuse(t *testing.T) {
	engine := &Engine{loadErr: errors.New("Class not registered")}
	status := engine.Handle("status", nil)
	if encodeJSON(status) != `{"ok":true,"platform":"win32","accessibility":false,"reason":"Windows UI Automation couldn't be loaded, so HANNAH can't control apps here (Class not registered)."}` {
		t.Fatalf("status %s", encodeJSON(status))
	}
	if access := engine.Handle("request-access", nil); access.OK() != true {
		t.Fatalf("request-access %s", encodeJSON(access))
	}
	if press := engine.Handle("press", nil); encodeJSON(press) != `{"ok":false,"code":"ACCESSIBILITY_UNAVAILABLE","error":"Windows UI Automation couldn't be loaded, so HANNAH can't control apps here (Class not registered)."}` {
		t.Fatalf("press %s", encodeJSON(press))
	}
	other := (&Engine{loadErr: errWindowsOnly}).Handle("status", nil)
	if encodeJSON(other) != `{"ok":false,"code":"UNSUPPORTED","error":"hannah-control runs on Windows only."}` {
		t.Fatalf("off Windows %s", encodeJSON(other))
	}
}

func TestBadRequests(t *testing.T) {
	s, _ := newDesktop()
	wantFailure(t, run(t, s, "fly", "{}"), "USAGE", "Unknown command: fly")
	wantFailure(t, run(t, s, "status", "[1]"), "BAD_INPUT", "The options aren't a JSON object.")
	wantFailure(t, run(t, s, "status", "{nope"), "BAD_INPUT", "The options aren't a JSON object.")
	wantFailure(t, run(t, s, "status", "null"), "BAD_INPUT", "The options aren't a JSON object.")
	wantFailure(t, run(t, s, "observe", `{"pid": 77}`), "APP_GONE", "That app isn't running any more.")
	s.foreground = 0
	wantFailure(t, run(t, s, "observe", `{}`), "NO_APP", "No app is in front (the desktop may be locked or not interactive).")
	if got := (&Engine{sys: s}).Handle("", nil); got.OK() || encodeJSON(got) != `{"ok":false,"code":"USAGE","error":"Usage: hannah-control.exe <command> (JSON options on stdin), or hannah-control.exe serve"}` {
		t.Fatalf("no command %s", encodeJSON(got))
	}
}

func TestRunningListsEachAppOnce(t *testing.T) {
	s, e := newDesktop()
	second := s.element("second", map[PropID]any{PropControlType: 50032, PropName: "other.txt - Notepad", PropProcessID: 4242, PropNativeWindowHandle: 0x0900})
	s.root.kids = append(s.root.kids, second)
	_ = e
	answer := run(t, s, "running", "")
	apps := answer["apps"].([]any)
	if len(apps) != 2 {
		t.Fatalf("apps %v", apps)
	}
	first := apps[0].(map[string]any)
	if first["name"] != "Windows Explorer" || first["bundleId"] != "explorer" || first["active"] != false {
		t.Fatalf("explorer %v", first)
	}
	if apps[1].(map[string]any)["active"] != true {
		t.Fatalf("notepad is in front %v", apps[1])
	}
}

func TestObserveReadsTheTreeButNeverAPasswordField(t *testing.T) {
	s, e := newDesktop()
	answer := run(t, s, "observe", "")
	wantOK(t, answer)
	text := encodeJSON((&Engine{sys: s}).Handle("observe", nil))
	if strings.Contains(text, "hunter2") {
		t.Fatalf("a password leaked into the observation: %s", text)
	}
	if got, want := keysOf(t, s, "observe", ""), []string{"ok", "app", "windows", "window", "focused", "elements", "text", "dialogs", "errors", "fingerprint"}; !reflect.DeepEqual(got, want) {
		t.Fatalf("observe keys %v, want %v", got, want)
	}
	window := answer["window"].(map[string]any)
	if window["title"] != "notes.txt - Notepad" || window["index"] != 0.0 || window["active"] != true || window["main"] != true || window["role"] != "Window" {
		t.Fatalf("window %v", window)
	}
	if !reflect.DeepEqual(window["frame"], map[string]any{"x": 0.0, "y": 0.0, "width": 1000.0, "height": 700.0}) {
		t.Fatalf("frame %v", window["frame"])
	}
	if !reflect.DeepEqual(answer["focused"], map[string]any{"role": "Edit", "label": "Text Editor"}) {
		t.Fatalf("focused %v", answer["focused"])
	}
	byPath := map[string]map[string]any{}
	for _, item := range answer["elements"].([]any) {
		node := item.(map[string]any)
		byPath[node["path"].(string)] = node
	}
	if editor := byPath["0.0"]; editor["role"] != "Edit" || editor["value"] != "Hello" || editor["focused"] != true || !reflect.DeepEqual(editor["actions"], []any{"Value"}) {
		t.Fatalf("editor %v", editor)
	}
	if apply := byPath["0.1"]; apply["label"] != "Apply" || apply["description"] != "Apply the changes" || !reflect.DeepEqual(apply["actions"], []any{"Invoke"}) {
		t.Fatalf("apply %v", apply)
	}
	password := byPath["0.2"]
	if password["secure"] != true || password["label"] != "Password" {
		t.Fatalf("password %v", password)
	}
	if _, ok := password["value"]; ok {
		t.Fatalf("a password field's value was read: %v", password)
	}
	if _, ok := byPath["0.2.0"]; ok {
		t.Fatal("the helper looked inside a password field")
	}
	if wrap := byPath["0.4"]; wrap["enabled"] != false || wrap["selected"] != true {
		t.Fatalf("checkbox %v", wrap)
	}
	if _, ok := byPath["0.5"]; ok {
		t.Fatal("an offscreen element was listed")
	}
	if volume := byPath["0.6"]; volume["value"] != "0.5" || !reflect.DeepEqual(volume["actions"], []any{"RangeValue"}) {
		t.Fatalf("slider %v", volume)
	}
	// Text roles' names and values (a password field's label is its name, never its contents).
	if answer["text"] != "Text Editor\nHello\nPassword\nError: the file wasn't found\n" {
		t.Fatalf("text %q", answer["text"])
	}
	if !reflect.DeepEqual(answer["errors"], []any{"Error: the file wasn't found"}) {
		t.Fatalf("errors %v", answer["errors"])
	}
	// Node keys in the PowerShell helper's order.
	nodes, _ := (&Engine{sys: s}).Handle("observe", nil).Get("elements")
	if got := nodes.([]any)[1].(*Obj).Keys(); !reflect.DeepEqual(got, []string{"path", "role", "label", "description", "actions", "frame"}) {
		t.Fatalf("node keys %v", got)
	}
	// The fingerprint stays while nothing changes and moves when the text does.
	again := run(t, s, "observe", "")
	if again["fingerprint"] != answer["fingerprint"] {
		t.Fatal("the fingerprint changed without a change")
	}
	e["editor"].props[PropValueValue] = "Hello!"
	if run(t, s, "observe", "")["fingerprint"] == answer["fingerprint"] {
		t.Fatal("the fingerprint didn't change with the text")
	}
	// frontmost is observe without the tree.
	front := run(t, s, "frontmost", `{"pid": 300}`)
	if _, ok := front["elements"]; ok || front["app"].(map[string]any)["name"] != "Windows Explorer" || front["window"].(map[string]any)["active"] != false {
		t.Fatalf("frontmost %v", front)
	}
	if _, ok := front["focused"]; ok {
		t.Fatalf("the focused element belongs to another app: %v", front)
	}
}

func TestObserveStopsAtItsLimits(t *testing.T) {
	s, e := newDesktop()
	for i := 0; i < 50; i++ {
		e["notepad"].kids = append(e["notepad"].kids, s.element("item", map[PropID]any{PropControlType: 50000, PropName: "Item", PropIsEnabled: true, PropBoundingRectangle: rect(1, 1, 5, 5)}))
	}
	answer := run(t, s, "observe", `{"maxNodes": 20}`)
	if len(answer["elements"].([]any)) != 20 || answer["truncated"] != true {
		t.Fatalf("got %d elements, truncated %v", len(answer["elements"].([]any)), answer["truncated"])
	}
}

func TestElementActionsCheckTheElementFirst(t *testing.T) {
	s, e := newDesktop()
	expect := `"expect": {"role": "Button", "label": "Apply"}`
	wantFailure(t, run(t, s, "press", `{"pid": 4242, "path": "0.1"}`), "BAD_INPUT", "Say which element you expect (role and label), so HANNAH doesn't act on the wrong one.")
	wantFailure(t, run(t, s, "press", `{"pid": 4242, `+expect+`}`), "BAD_INPUT", "Give the element's path from the last observation.")
	wantFailure(t, run(t, s, "press", `{"pid": 4242, "path": "0.-1", `+expect+`}`), "BAD_INPUT", "An element path looks like 0.3.1.")
	wantFailure(t, run(t, s, "press", `{"pid": 4242, "path": "3", `+expect+`}`), "CHANGED", "That window isn't there any more. Look at the screen again.")
	wantFailure(t, run(t, s, "press", `{"pid": 4242, "path": "0.9", `+expect+`}`), "CHANGED", "The interface changed: that element isn't there any more. Look again before acting.")
	wantFailure(t, run(t, s, "press", `{"pid": 4242, "path": "0.0", `+expect+`}`), "CHANGED", "The interface changed: expected a Button but found a Edit. Look again before acting.")
	wantFailure(t, run(t, s, "press", `{"pid": 4242, "path": "0.1", "expect": {"role": "Button", "label": "Send"}}`), "CHANGED", `The interface changed: expected "Send" but found "Apply". Look again before acting.`)
	wantFailure(t, run(t, s, "press", `{"pid": 4242, "path": "0.4", "expect": {"role": "CheckBox", "label": "Word wrap"}}`), "DISABLED", "That element is disabled right now.")
	// The window that took the observed one's index isn't it.
	wantFailure(t, run(t, s, "press", `{"pid": 4242, "path": "0.1", "expectWindow": "old.txt - Notepad", `+expect+`}`), "CHANGED", `The window HANNAH observed isn't the one there now ("notes.txt - Notepad"). Look again before acting.`)
	if len(s.log) != 0 {
		t.Fatalf("something was done: %v", s.log)
	}
	pressed := run(t, s, "press", `{"pid": 4242, "path": "0.1", "expectWindow": "notes.txt - Notepad", `+expect+`}`)
	if pressed["action"] != "Invoke" || !reflect.DeepEqual(s.log, []string{"invoke apply"}) {
		t.Fatalf("press %v, log %v", pressed, s.log)
	}
	// The app went away mid-action.
	e["apply"].actErr = &UIAError{HResult: 0x80040201, Message: "The element is not available."}
	wantFailure(t, run(t, s, "press", `{"pid": 4242, "path": "0.1", `+expect+`}`), "CHANGED", "The interface changed: that element went away. Look again before acting.")
	e["apply"].actErr = &UIAError{HResult: 0x80070005, Message: "Access is denied."}
	wantFailure(t, run(t, s, "press", `{"pid": 4242, "path": "0.1", `+expect+`}`), "ACTION_FAILED", "The app refused to press it (Access is denied.).")
	e["apply"].actErr = nil
	e["apply"].patterns = map[PatternID]bool{}
	wantFailure(t, run(t, s, "press", `{"pid": 4242, "path": "0.1", `+expect+`}`), "NO_ACTION", "That Button can't be pressed through UI Automation; use a click at its position instead.")
}

func TestPasswordFieldsAreRefused(t *testing.T) {
	s, e := newDesktop()
	expect := `"expect": {"role": "Edit", "label": "Password"}`
	wantFailure(t, run(t, s, "set-value", `{"pid": 4242, "path": "0.2", "value": "x", `+expect+`}`), "SECURE_FIELD", "HANNAH never types into password fields.")
	wantFailure(t, run(t, s, "select-text", `{"pid": 4242, "path": "0.2", `+expect+`}`), "SECURE_FIELD", "HANNAH never touches password fields.")
	// Typing while a password field has the focus.
	s.focused = e["password"]
	wantFailure(t, run(t, s, "type", `{"pid": 4242, "text": "hunter2"}`), "SECURE_FIELD", "The focused field is a password field. HANNAH never types passwords.")
	if len(s.log) != 0 || len(s.sent) != 0 {
		t.Fatalf("something was done: %v %v", s.log, s.sent)
	}
}

func TestSetValueFocusSelectAndRange(t *testing.T) {
	s, e := newDesktop()
	expect := `"expect": {"role": "Edit", "label": "Text Editor"}`
	set := run(t, s, "set-value", `{"pid": 4242, "path": "0.0", "value": "  New text ", `+expect+`}`)
	if set["value"] != "New text" || e["editor"].props[PropValueValue] != "  New text " {
		t.Fatalf("set-value %v", set)
	}
	wantFailure(t, run(t, s, "set-value", `{"pid": 4242, "path": "0.0", `+expect+`}`), "BAD_INPUT", "Give the text to put in the field.")
	e["editor"].props[PropValueIsReadOnly] = true
	wantFailure(t, run(t, s, "set-value", `{"pid": 4242, "path": "0.0", "value": "x", `+expect+`}`), "NOT_SETTABLE", "That Edit doesn't accept text through UI Automation; focus it and type instead.")
	selected := run(t, s, "select-text", `{"pid": 4242, "path": "0.0", "location": 6, "length": 5, `+expect+`}`)
	if selected["selected"] != "world" {
		t.Fatalf("select-text %v", selected)
	}
	focus := run(t, s, "focus", `{"pid": 4242, "path": "0.1", "expect": {"role": "Button", "label": "Apply"}}`)
	if focus["focused"] != true {
		t.Fatalf("focus %v", focus)
	}
	slider := `"expect": {"role": "Slider", "label": "Volume"}`
	up := run(t, s, "increment", `{"pid": 4242, "path": "0.6", `+slider+`}`)
	if up["value"] != "0.6" {
		t.Fatalf("increment %v", up)
	}
	e["volume"].props[PropRangeValueValue] = 0.95
	if top := run(t, s, "increment", `{"pid": 4242, "path": "0.6", `+slider+`}`); top["value"] != "1" {
		t.Fatalf("increment stops at the maximum: %v", top)
	}
	if down := run(t, s, "decrement", `{"pid": 4242, "path": "0.6", `+slider+`}`); down["value"] != "0.9" {
		t.Fatalf("decrement %v", down)
	}
	wantFailure(t, run(t, s, "show-menu", `{"pid": 4242, "path": "0.6", `+slider+`}`), "ACTION_FAILED", "That element has no menu UI Automation can open; use a right-click at its position instead.")
}

func TestWindowsOnArmHandsDoubleArgumentsToPowerShell(t *testing.T) {
	s, _ := newDesktop()
	s.doubles = false
	wantFailure(t, run(t, s, "increment", `{"pid": 4242, "path": "0.6", "expect": {"role": "Slider", "label": "Volume"}}`), "HELPER_FALLBACK", "")
	wantFailure(t, run(t, s, "window", `{"pid": 4242, "action": "move", "x": 5, "y": 5}`), "HELPER_FALLBACK", "")
	if len(s.log) != 0 {
		t.Fatalf("something was done before falling back: %v", s.log)
	}
	if minimized := run(t, s, "window", `{"pid": 4242, "action": "minimize"}`); minimized["ok"] != true {
		t.Fatalf("other window actions don't need PowerShell: %v", minimized)
	}
}

func TestInputGoesOnlyToTheAppAndWindowObserved(t *testing.T) {
	s, _ := newDesktop()
	// Another app is in front now.
	wantFailure(t, run(t, s, "type", `{"pid": 300, "text": "x"}`), "CHANGED", "Another app is in front now, not the one HANNAH observed. Look again before acting.")
	wantFailure(t, run(t, s, "click", `{"pid": 300, "x": 5, "y": 5}`), "CHANGED", "Another app is in front now, not the one HANNAH observed. Look again before acting.")
	wantFailure(t, run(t, s, "scroll", `{"pid": 300, "dy": 1}`), "CHANGED", "")
	wantFailure(t, run(t, s, "drag", `{"pid": 300, "fromX": 1, "fromY": 1, "toX": 5, "toY": 5}`), "CHANGED", "")
	wantFailure(t, run(t, s, "key", `{"pid": 300, "key": "s", "modifiers": ["ctrl"]}`), "CHANGED", "")
	// The same app, another window in front.
	wantFailure(t, run(t, s, "type", `{"pid": 4242, "text": "x", "expectWindow": "old.txt - Notepad"}`), "CHANGED", `The window HANNAH observed isn't the one there now ("notes.txt - Notepad"). Look again before acting.`)
	if len(s.sent) != 0 {
		t.Fatalf("input was sent: %v", s.sent)
	}
	// Without a pid there's nothing to compare with (the app sends one with every action).
	typed := run(t, s, "type", `{"text": "ok"}`)
	if typed["typed"] != 2.0 || len(s.sent) != 4 {
		t.Fatalf("type %v, sent %d", typed, len(s.sent))
	}
}

func TestTypingStopsWhenTheWindowInFrontChanges(t *testing.T) {
	s, _ := newDesktop()
	s.onSend = func(batch int) {
		if batch == 1 {
			s.foreground = 0x2020
		}
	}
	answer := run(t, s, "type", `{"pid": 4242, "text": "`+strings.Repeat("a", 40)+`"}`)
	wantFailure(t, answer, "CHANGED", "The window in front changed while HANNAH was typing; she stopped after 16 characters.")
	if len(s.sent) != 32 {
		t.Fatalf("sent %d events after the window changed", len(s.sent))
	}
}

func TestTypingUnicodeLineBreaksAndTabs(t *testing.T) {
	s, _ := newDesktop()
	answer := run(t, s, "type", `{"pid": 4242, "text": "a\r\nb\tcé😀", "expectWindow": "notes.txt - Notepad"}`)
	if answer["typed"] != 9.0 { // C# counts UTF-16 units: a CR LF b TAB c é and the emoji's two halves
		t.Fatalf("typed %v", answer)
	}
	want := []InputEvent{
		keyInput(0, 'a', keyUnicode), keyInput(0, 'a', keyUnicode|keyUp),
		keyInput(0x0D, 0, 0), keyInput(0x0D, 0, keyUp),
		keyInput(0, 'b', keyUnicode), keyInput(0, 'b', keyUnicode|keyUp),
		keyInput(0x09, 0, 0), keyInput(0x09, 0, keyUp),
		keyInput(0, 'c', keyUnicode), keyInput(0, 'c', keyUnicode|keyUp),
		keyInput(0, 0xe9, keyUnicode), keyInput(0, 0xe9, keyUnicode|keyUp),
		keyInput(0, 0xd83d, keyUnicode), keyInput(0, 0xd83d, keyUnicode|keyUp),
		keyInput(0, 0xde00, keyUnicode), keyInput(0, 0xde00, keyUnicode|keyUp),
	}
	if !reflect.DeepEqual(s.sent, want) {
		t.Fatalf("sent %v", s.sent)
	}
	wantFailure(t, run(t, s, "type", `{"pid": 4242, "text": ""}`), "BAD_INPUT", "Give the text to type.")
	// Past its deadline, typing stops between batches.
	s.sent = nil
	s.onSend = func(int) { s.now = s.now.Add(20_000_000_000) }
	wantFailure(t, run(t, s, "type", `{"pid": 4242, "text": "`+strings.Repeat("b", 20)+`"}`), "TIMEOUT", "Typing took too long; HANNAH stopped after 16 characters.")
}

func TestKeys(t *testing.T) {
	s, _ := newDesktop()
	// No Command key on Windows, refused before anything else (even with another app in front).
	wantFailure(t, run(t, s, "key", `{"pid": 300, "key": "s", "modifiers": ["cmd"]}`), "BAD_INPUT", "There's no Command key on Windows: use ctrl for shortcuts (ctrl+s), or win for the Windows key.")
	wantFailure(t, run(t, s, "key", `{"key": "s", "modifiers": ["hyper"]}`), "BAD_INPUT", "Unknown modifier hyper. Use ctrl, shift, alt or win.")
	wantFailure(t, run(t, s, "key", `{"key": "printscreen"}`), "BAD_INPUT", "Unknown key. Use a letter, digit, or return, tab, space, delete, escape, arrows, home, end, page up/down, f1-f12.")
	if len(s.sent) != 0 {
		t.Fatal("a refused key was sent")
	}
	answer := run(t, s, "key", `{"pid": 4242, "key": "End", "modifiers": ["Ctrl", "shift"]}`)
	if answer["key"] != "end" || !reflect.DeepEqual(answer["modifiers"], []any{"Ctrl", "shift"}) {
		t.Fatalf("key %v", answer)
	}
	want := []InputEvent{
		keyInput(0x11, 0x111, 0), keyInput(0x10, 0x110, 0),
		keyInput(0x23, 0x123, keyExtended), keyInput(0x23, 0x123, keyExtended|keyUp),
		keyInput(0x10, 0x110, keyUp), keyInput(0x11, 0x111, keyUp),
	}
	if !reflect.DeepEqual(s.sent, want) {
		t.Fatalf("sent %v", s.sent)
	}
	if plain := run(t, s, "key", `{"key": "7"}`); !reflect.DeepEqual(plain["modifiers"], []any{}) {
		t.Fatalf("no modifiers %v", plain)
	}
}

func TestPointerInput(t *testing.T) {
	s, _ := newDesktop()
	wantFailure(t, run(t, s, "click", `{"pid": 4242, "x": 5000, "y": 5}`), "OFF_SCREEN", "That point is off the screen.")
	wantFailure(t, run(t, s, "click", `{"pid": 4242, "x": "5", "y": 5}`), "BAD_INPUT", "Give x and y in screen pixels.")
	click := run(t, s, "click", `{"pid": 4242, "x": 960, "y": 540.5, "button": "right", "count": 9}`)
	if !reflect.DeepEqual(click, map[string]any{"ok": true, "x": 960.0, "y": 540.5, "button": "right", "count": 3.0}) {
		t.Fatalf("click %v", click)
	}
	if text := encodeJSON((&Engine{sys: s}).Handle("click", []byte(`{"x": 960, "y": 540}`))); text != `{"ok":true,"x":960,"y":540,"button":"left","count":1}` {
		t.Fatalf("click %s", text)
	}
	move := s.sent[7] // after the first click's move and three right clicks
	if !move.Mouse || move.Flags != mouseMove|mouseAbsolute|mouseVirtualDesk || move.Dx != 32785 || move.Dy != 32798 {
		t.Fatalf("move %+v", move)
	}
	if len(s.sent) != 1+3*2+1+2 {
		t.Fatalf("sent %d", len(s.sent))
	}
	s.sent = nil
	scroll := run(t, s, "scroll", `{"pid": 4242, "dy": -80, "dx": 2}`)
	if scroll["dy"] != -50.0 || scroll["dx"] != 2.0 || len(s.sent) != 2 || s.sent[0].Data != uint32(0xffffe890) || s.sent[1].Flags != mouseHWheel || s.sent[1].Data != uint32(0xffffff10) {
		t.Fatalf("scroll %v %+v", scroll, s.sent)
	}
	s.sent = nil
	drag := run(t, s, "drag", `{"pid": 4242, "fromX": 10, "fromY": 10, "toX": 110, "toY": 210}`)
	if !reflect.DeepEqual(drag["to"], map[string]any{"x": 110.0, "y": 210.0}) || len(s.sent) != 1+1+20+1 {
		t.Fatalf("drag %v, %d events", drag, len(s.sent))
	}
	// Windows refused the input (a secure desktop is up).
	s.accept = 0
	wantFailure(t, run(t, s, "click", `{"x": 1, "y": 1}`), "INPUT_BLOCKED", "Windows didn't accept the input (error 5). A secure screen (a UAC prompt or the lock screen) may be up, or the desktop isn't interactive.")
}

func TestActivateQuitAndWindows(t *testing.T) {
	s, e := newDesktop()
	activated := run(t, s, "activate", `{"pid": 300}`)
	if activated["frontmost"] != true || activated["app"].(map[string]any)["active"] != true {
		t.Fatalf("activate %v", activated)
	}
	wantFailure(t, run(t, s, "quit", `{"pid": 300}`), "REFUSED", "File Explorer is also the Windows desktop and taskbar, so HANNAH doesn't quit it. Close its folder windows instead.")
	quit := run(t, s, "quit", `{"pid": 4242}`)
	if quit["app"].(map[string]any)["name"] != "Notepad" || s.log[len(s.log)-1] != "close-main 4242" {
		t.Fatalf("quit %v %v", quit, s.log)
	}
	// No main window: the windows' close buttons (Window pattern), never a kill.
	s.closeMain[4242] = false
	run(t, s, "quit", `{"pid": 4242}`)
	if s.log[len(s.log)-1] != "close notepad" {
		t.Fatalf("log %v", s.log)
	}
	e["notepad"].patterns = map[PatternID]bool{}
	wantFailure(t, run(t, s, "quit", `{"pid": 4242}`), "ACTION_FAILED", "The app didn't accept the request to close.")
	e["notepad"].patterns = map[PatternID]bool{PatternWindow: true, PatternTransform: true}

	minimized := run(t, s, "window", `{"pid": 4242, "index": 0, "expectTitle": "notes.txt - Notepad", "action": "minimize"}`)
	windows := minimized["windows"].([]any)
	if windows[0].(map[string]any)["minimized"] != true {
		t.Fatalf("minimize %v", minimized)
	}
	if _, ok := windows[0].(map[string]any)["frame"]; ok {
		t.Fatal("a minimized window has no frame")
	}
	wantFailure(t, run(t, s, "window", `{"pid": 4242, "index": 0, "expectTitle": "other", "action": "restore"}`), "CHANGED", "That window's title changed. Look again before acting.")
	wantFailure(t, run(t, s, "window", `{"pid": 4242, "index": 4, "action": "restore"}`), "CHANGED", "That window isn't there any more.")
	wantFailure(t, run(t, s, "window", `{"pid": 4242, "index": 0, "action": "spin"}`), "BAD_INPUT", "A window action is raise, minimize, restore, fullscreen, close, move or resize.")
	maximized := run(t, s, "window", `{"pid": 4242, "index": 0, "action": "fullscreen"}`)
	if maximized["windows"].([]any)[0].(map[string]any)["maximized"] != true {
		t.Fatalf("fullscreen %v", maximized)
	}
	e["notepad"].props[PropTransformCanMove] = false
	wantFailure(t, run(t, s, "window", `{"pid": 4242, "index": 0, "action": "move", "x": 1, "y": 1}`), "ACTION_FAILED", "That window can't be moved.")
	e["notepad"].props[PropWindowCanMinimize] = false
	wantFailure(t, run(t, s, "window", `{"pid": 4242, "index": 0, "action": "minimize"}`), "ACTION_FAILED", "That window can't be minimized.")
	e["notepad"].actErr = &UIAError{HResult: 0x80131509, Message: "Operation is not valid due to the current state of the object."}
	wantFailure(t, run(t, s, "window", `{"pid": 4242, "index": 0, "action": "restore"}`), "ACTION_FAILED", "Windows refused it (Operation is not valid due to the current state of the object.).")
}

func TestStoreAppsAreTheAppInsideTheFrame(t *testing.T) {
	s, _ := newDesktop()
	inner := s.element("calc-content", map[PropID]any{PropControlType: 50033, PropName: "Calculator", PropProcessID: 5000})
	frame := s.element("frame", map[PropID]any{PropControlType: 50032, PropName: "Calculator", PropProcessID: 6000, PropNativeWindowHandle: 0x3030, PropBoundingRectangle: rect(0, 0, 300, 500)}, PatternWindow)
	frame.kids = []*fakeElement{inner}
	s.root.kids = append(s.root.kids, frame)
	s.processes[6000] = "ApplicationFrameHost"
	s.processes[5000] = "CalculatorApp"
	s.windowPids[0x3030] = 6000
	s.foreground = 0x3030
	status := run(t, s, "status", "")
	if status["frontmost"].(map[string]any)["bundleId"] != "CalculatorApp" || status["frontmost"].(map[string]any)["pid"] != 5000.0 {
		t.Fatalf("status %v", status)
	}
}
