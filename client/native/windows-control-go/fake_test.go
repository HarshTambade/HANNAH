package main

// A small fake Windows desktop for the tests: top-level windows with UI Automation trees, a
// foreground window, a process list, a focused element and SendInput. It records what the helper
// did, so the tests can check that a refusal sent nothing.

import (
	"fmt"
	"time"
)

type fakeElement struct {
	sys      *fakeSystem
	name     string // for the action log
	props    map[PropID]any
	kids     []*fakeElement
	patterns map[PatternID]bool
	text     string
	actErr   error // returned by every action
	gone     bool  // Current fails as if the element went away
}

func (e *fakeElement) Prop(id PropID, cached bool) any {
	if e.gone {
		return nil
	}
	return e.props[id]
}

func (e *fakeElement) Current(id PropID) (any, error) {
	if e.gone {
		return nil, &UIAError{HResult: 0x80040201, Message: "The element is not available."}
	}
	return e.props[id], nil
}

func (e *fakeElement) Children(cache CacheKind) []Element {
	var kids []Element
	for _, kid := range e.kids {
		kids = append(kids, kid)
	}
	return kids
}

func (e *fakeElement) HasPattern(id PatternID) bool { return e.patterns[id] }

func (e *fakeElement) act(what string) error {
	e.sys.log = append(e.sys.log, what+" "+e.name)
	return e.actErr
}

func (e *fakeElement) Invoke(wait time.Duration) (bool, error) {
	return true, e.act("invoke")
}
func (e *fakeElement) Toggle() error {
	if err := e.act("toggle"); err != nil {
		return err
	}
	if e.props[PropToggleState] == toggleOn {
		e.props[PropToggleState] = 0
	} else {
		e.props[PropToggleState] = toggleOn
	}
	return nil
}
func (e *fakeElement) Select() error   { return e.act("select") }
func (e *fakeElement) Expand() error   { return e.act("expand") }
func (e *fakeElement) Collapse() error { return e.act("collapse") }
func (e *fakeElement) SetValue(text string) error {
	if err := e.act("set-value"); err != nil {
		return err
	}
	e.props[PropValueValue] = text
	return nil
}
func (e *fakeElement) SetRangeValue(value float64) error {
	if err := e.act("set-range"); err != nil {
		return err
	}
	e.props[PropRangeValueValue] = value
	return nil
}
func (e *fakeElement) DocumentText(max int) (string, error) { return utf16Prefix(e.text, max), nil }
func (e *fakeElement) SelectText(location, length, max int) (string, error) {
	if err := e.act("select-text"); err != nil {
		return "", err
	}
	units := []rune(e.text)
	end := min(len(units), location+length)
	return string(units[min(location, end):end]), nil
}
func (e *fakeElement) SetFocus() error {
	if err := e.act("focus"); err != nil {
		return err
	}
	e.props[PropHasKeyboardFocus] = true
	e.sys.focused = e
	return nil
}
func (e *fakeElement) SetVisualState(state int) error {
	if err := e.act(fmt.Sprintf("visual-state-%d", state)); err != nil {
		return err
	}
	e.props[PropWindowVisualState] = state
	return nil
}
func (e *fakeElement) Close() error            { return e.act("close") }
func (e *fakeElement) Move(x, y float64) error { return e.act("move") }
func (e *fakeElement) Resize(w, h float64) error {
	return e.act("resize")
}

type fakeSystem struct {
	root         *fakeElement
	foreground   uintptr
	windowPids   map[uintptr]int
	processes    map[int]string
	descriptions map[int]string
	focused      *fakeElement
	screen       Screen
	sent         []InputEvent
	accept       int // inputs accepted per SendInput; -1 for all
	onSend       func(batch int)
	batches      int
	closeMain    map[int]bool
	doubles      bool
	now          time.Time
	log          []string
	requests     int
	open         int // BeginRequest without EndRequest
}

func (s *fakeSystem) BeginRequest() { s.requests++; s.open++ }
func (s *fakeSystem) EndRequest()   { s.open-- }
func (s *fakeSystem) Root() (Element, error) {
	return s.root, nil
}
func (s *fakeSystem) ElementFromHandle(hwnd uintptr) (Element, error) {
	for _, window := range s.root.kids {
		if uintptr(window.props[PropNativeWindowHandle].(int)) == hwnd {
			return window, nil
		}
	}
	return nil, &UIAError{HResult: 0x80040201, Message: "The element is not available."}
}
func (s *fakeSystem) FocusedElement() (Element, error) {
	if s.focused == nil {
		return nil, &UIAError{HResult: 0x80004005, Message: "Unspecified error."}
	}
	return s.focused, nil
}
func (s *fakeSystem) ForegroundWindow() uintptr        { return s.foreground }
func (s *fakeSystem) WindowProcessID(hwnd uintptr) int { return s.windowPids[hwnd] }
func (s *fakeSystem) ForceForeground(hwnd uintptr) {
	s.log = append(s.log, fmt.Sprintf("foreground %#x", hwnd))
	s.foreground = hwnd
}
func (s *fakeSystem) ProcessExists(pid int) bool { _, ok := s.processes[pid]; return ok }
func (s *fakeSystem) ProcessName(pid int) (string, bool) {
	name, ok := s.processes[pid]
	return name, ok
}
func (s *fakeSystem) FileDescription(pid int) (string, bool) {
	name, ok := s.descriptions[pid]
	return name, ok
}
func (s *fakeSystem) CloseMainWindow(pid int) bool {
	s.log = append(s.log, fmt.Sprintf("close-main %d", pid))
	return s.closeMain[pid]
}
func (s *fakeSystem) VirtualScreen() Screen { return s.screen }
func (s *fakeSystem) SendInput(events []InputEvent) (int, uint32) {
	s.batches++
	if s.accept >= 0 && s.accept < len(events) {
		return s.accept, 5
	}
	s.sent = append(s.sent, events...)
	if s.onSend != nil {
		s.onSend(s.batches)
	}
	return len(events), 0
}
func (s *fakeSystem) MapVirtualKey(vk uint16) uint16 { return vk + 0x100 }
func (s *fakeSystem) DoubleArguments() bool          { return s.doubles }
func (s *fakeSystem) Sleep(d time.Duration)          { s.now = s.now.Add(d) }
func (s *fakeSystem) Now() time.Time                 { return s.now }

func (s *fakeSystem) element(name string, props map[PropID]any, patterns ...PatternID) *fakeElement {
	e := &fakeElement{sys: s, name: name, props: props, patterns: map[PatternID]bool{}}
	for _, pattern := range patterns {
		e.patterns[pattern] = true
	}
	return e
}

func rect(x, y, w, h float64) Rect { return Rect{X: x, Y: y, Width: w, Height: h} }

// newDesktop: Notepad (pid 4242) in front with an editor, a button, a password field (with a child
// that must never be walked), an error line and a checked box; File Explorer (pid 300) behind.
func newDesktop() (*fakeSystem, map[string]*fakeElement) {
	s := &fakeSystem{
		windowPids:   map[uintptr]int{0x1010: 4242, 0x2020: 300},
		processes:    map[int]string{4242: "notepad", 300: "explorer", 999: "hannah"},
		descriptions: map[int]string{4242: "Notepad", 300: "Windows Explorer"},
		screen:       Screen{Left: 0, Top: 0, Width: 1920, Height: 1080},
		accept:       -1,
		closeMain:    map[int]bool{4242: true},
		doubles:      true,
		now:          time.Unix(1_700_000_000, 0),
	}
	e := map[string]*fakeElement{}
	e["editor"] = s.element("editor", map[PropID]any{
		PropControlType: 50004, PropName: "Text Editor", PropIsEnabled: true, PropBoundingRectangle: rect(10, 60, 980, 600),
		PropIsValueAvailable: true, PropValueValue: "Hello", PropValueIsReadOnly: false, PropIsTextAvailable: true, PropHasKeyboardFocus: true, PropProcessID: 4242,
	}, PatternValue, PatternText)
	e["editor"].text = "Hello world"
	e["apply"] = s.element("apply", map[PropID]any{
		PropControlType: 50000, PropName: "Apply", PropIsEnabled: true, PropBoundingRectangle: rect(10, 10, 60, 24), PropIsInvokeAvailable: true, PropHelpText: "Apply the changes",
	}, PatternInvoke)
	e["secret-child"] = s.element("secret-child", map[PropID]any{
		PropControlType: 50020, PropName: "hunter2 inside", PropIsEnabled: true, PropBoundingRectangle: rect(100, 10, 10, 10),
	})
	e["password"] = s.element("password", map[PropID]any{
		PropControlType: 50004, PropName: "Password", PropIsEnabled: true, PropIsPassword: true, PropBoundingRectangle: rect(100, 10, 120, 24),
		PropIsValueAvailable: true, PropValueValue: "hunter2", PropIsTextAvailable: true,
	}, PatternValue, PatternText)
	e["password"].kids = []*fakeElement{e["secret-child"]}
	e["status"] = s.element("status", map[PropID]any{
		PropControlType: 50020, PropName: "Error: the file wasn't found", PropIsEnabled: true, PropBoundingRectangle: rect(10, 670, 300, 20),
	})
	e["wrap"] = s.element("wrap", map[PropID]any{
		PropControlType: 50002, PropName: "Word wrap", PropIsEnabled: false, PropBoundingRectangle: rect(400, 10, 80, 24), PropIsToggleAvailable: true, PropToggleState: toggleOn,
	}, PatternToggle)
	e["hidden"] = s.element("hidden", map[PropID]any{
		PropControlType: 50000, PropName: "Offscreen", PropIsEnabled: true, PropBoundingRectangle: rect(5000, 10, 60, 24), PropIsOffscreen: true, PropIsInvokeAvailable: true,
	}, PatternInvoke)
	e["volume"] = s.element("volume", map[PropID]any{
		PropControlType: 50015, PropName: "Volume", PropIsEnabled: true, PropBoundingRectangle: rect(500, 10, 100, 24), PropIsRangeValueAvailable: true,
		PropRangeValueValue: 0.5, PropRangeValueSmallChange: 0.1, PropRangeValueMinimum: 0.0, PropRangeValueMaximum: 1.0, PropRangeValueIsReadOnly: false,
	}, PatternRangeValue)
	e["notepad"] = s.element("notepad", map[PropID]any{
		PropControlType: 50032, PropName: "notes.txt - Notepad", PropProcessID: 4242, PropNativeWindowHandle: 0x1010, PropIsEnabled: true,
		PropBoundingRectangle: rect(0, 0, 1000, 700), PropWindowVisualState: visualNormal, PropWindowCanMinimize: true, PropWindowCanMaximize: true,
		PropTransformCanMove: true, PropTransformCanResize: true,
	}, PatternWindow, PatternTransform)
	e["notepad"].kids = []*fakeElement{e["editor"], e["apply"], e["password"], e["status"], e["wrap"], e["hidden"], e["volume"]}
	e["explorer"] = s.element("explorer", map[PropID]any{
		PropControlType: 50032, PropName: "Documents", PropProcessID: 300, PropNativeWindowHandle: 0x2020, PropIsEnabled: true,
		PropBoundingRectangle: rect(100, 100, 800, 600), PropWindowVisualState: visualNormal,
	}, PatternWindow)
	s.root = s.element("desktop", map[PropID]any{PropControlType: 50033, PropName: "Desktop 1"})
	// Explorer's window has the bigger handle but comes first in the tree: windows are ordered by handle.
	s.root.kids = []*fakeElement{e["explorer"], e["notepad"]}
	s.foreground = 0x1010
	s.focused = e["editor"]
	return s, e
}
