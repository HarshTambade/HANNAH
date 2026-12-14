package main

// The commands, ported from the PowerShell helper's C# (HannahUiaHelper in
// client/native/windows-control/hannah_uia_control.ps1) one function at a time: the same
// answers, the same checks and the same refusals. The rules about when HANNAH may act live in the
// app (plugins/desktop-tools/electron/dist/control.mjs); the helper observes and acts as told,
// re-checks what's in front right before sending input, and refuses password fields itself.

import (
	"fmt"
	"math"
	"sort"
	"strings"
	"time"
)

// Engine answers requests. sys is nil when UI Automation couldn't be started (loadErr says why).
type Engine struct {
	sys     System
	loadErr error
}

// Handle answers one request: the command and its JSON options in, one answer out (never panics).
func (e *Engine) Handle(command string, raw []byte) *Obj {
	if command == "" {
		return failure("USAGE", "Usage: hannah-control.exe <command> (JSON options on stdin), or hannah-control.exe serve")
	}
	if e.sys == nil {
		if e.loadErr == errWindowsOnly {
			return failure("UNSUPPORTED", errWindowsOnly.Error())
		}
		reason := "Windows UI Automation couldn't be loaded, so HANNAH can't control apps here (" + errorText(e.loadErr) + ")."
		if command == "status" || command == "request-access" {
			return NewObj().Set("ok", true).Set("platform", "win32").Set("accessibility", false).Set("reason", reason)
		}
		return failure("ACCESSIBILITY_UNAVAILABLE", reason)
	}
	answer := Run(e.sys, command, raw)
	// status says which helper answered (the PowerShell helper says how it loaded its C# instead).
	if command == "status" && answer.OK() {
		tagged := NewObj().Set("ok", true).Set("helper", "go")
		for _, key := range answer.keys[1:] {
			tagged.Set(key, answer.vals[key])
		}
		return tagged
	}
	return answer
}

func errorText(err error) string {
	if err == nil {
		return "unknown error"
	}
	return err.Error()
}

// request is one request's state: its options, its deadline and what it looked up.
type request struct {
	sys      System
	in       Options
	deadline time.Time
	names    map[int][2]string
}

// Run answers one request on a working System.
func Run(sys System, command string, raw []byte) (answer *Obj) {
	sys.BeginRequest()
	defer sys.EndRequest()
	defer func() {
		if recovered := recover(); recovered != nil {
			answer = failure("INTERNAL", fmt.Sprintf("The UI Automation call failed: %v", recovered))
		}
	}()
	in, err := parseOptions(raw)
	if err != nil {
		return answerFor(nil, err)
	}
	r := &request{sys: sys, in: in, names: map[int][2]string{}}
	// The app gives up on a request at 20 s; answer before that.
	r.deadline = sys.Now().Add(time.Duration(clampInt(in.Integer("timeoutMs", 15000), 1000, 16000)) * time.Millisecond)
	result, err := r.dispatch(command)
	return answerFor(result, err)
}

func answerFor(result *Obj, err error) *Obj {
	if err != nil {
		if helperError, ok := err.(*HelperError); ok {
			return failure(helperError.Code, helperError.Message)
		}
		if isNotAvailable(err) {
			return failure("CHANGED", "The interface changed: that element went away. Look again before acting.")
		}
		return failure("INTERNAL", "The UI Automation call failed: "+err.Error())
	}
	answer := NewObj().Set("ok", true)
	for _, key := range result.keys {
		answer.Set(key, result.vals[key])
	}
	return answer
}

func (r *request) dispatch(command string) (*Obj, error) {
	switch command {
	case "status":
		return r.status()
	case "request-access":
		// Windows has no per-app accessibility permission to ask for: report what's there.
		status, err := r.status()
		if err != nil {
			return nil, err
		}
		accessibility, _ := status.Get("accessibility")
		return NewObj().Set("accessibility", accessibility), nil
	case "running":
		return r.running()
	case "frontmost", "observe":
		return r.look(command)
	case "press", "show-menu", "focus", "set-value", "select-text", "increment", "decrement":
		if (command == "increment" || command == "decrement") && !r.sys.DoubleArguments() {
			return nil, errNeedsFallback
		}
		return r.actOnElement(command)
	case "click":
		return r.click()
	case "drag":
		return r.drag()
	case "scroll":
		return r.scroll()
	case "type":
		return r.typeText()
	case "key":
		return r.key()
	case "activate":
		return r.activate()
	case "quit":
		return r.quit()
	case "window":
		if action, _ := r.in.Text("action"); (action == "move" || action == "resize") && !r.sys.DoubleArguments() {
			return nil, errNeedsFallback
		}
		return r.windowCommand()
	default:
		return nil, fail("USAGE", "Unknown command: "+command)
	}
}

// ----- UI Automation helpers -----

func flag(element Element, id PropID, cached bool) bool {
	v, _ := element.Prop(id, cached).(bool)
	return v
}

func str(element Element, id PropID, cached bool) (string, bool) {
	v, ok := element.Prop(id, cached).(string)
	return v, ok
}

func clipProp(element Element, id PropID, cached bool, limit int) (string, bool) {
	if v, ok := str(element, id, cached); ok {
		return clip(v, limit)
	}
	return "", false
}

func roleOf(element Element, cached bool) string {
	id, ok := element.Prop(PropControlType, cached).(int)
	if !ok {
		return ""
	}
	return controlTypeName(id)
}

// labelOf is what a person would call it. A password field's name is its label, never its contents.
func labelOf(element Element, cached bool) (string, bool) {
	if name, ok := clipProp(element, PropName, cached, 200); ok {
		return name, true
	}
	if labelledBy, ok := element.Prop(PropLabeledBy, cached).(Element); ok && labelledBy != nil {
		if name, err := labelledBy.Current(PropName); err == nil {
			if text, ok := name.(string); ok {
				if label, ok := clip(text, 200); ok {
					return label, true
				}
			}
		}
	}
	return clipProp(element, PropHelpText, cached, 200)
}

func rectObject(rect Rect) *Obj {
	if math.IsInf(rect.X, 0) || math.IsNaN(rect.X) || rect.Width <= 0 || rect.Height <= 0 {
		return nil
	}
	return NewObj().
		Set("x", csInt(math.RoundToEven(rect.X))).
		Set("y", csInt(math.RoundToEven(rect.Y))).
		Set("width", csInt(math.RoundToEven(rect.Width))).
		Set("height", csInt(math.RoundToEven(rect.Height)))
}

func frameOf(element Element, cached bool) *Obj {
	if rect, ok := element.Prop(PropBoundingRectangle, cached).(Rect); ok {
		return rectObject(rect)
	}
	return nil
}

// valueOf is the text a field or document shows. Never a password field's.
func valueOf(element Element, role string, cached bool, limit int) (string, bool) {
	if flag(element, PropIsPassword, cached) {
		return "", false
	}
	if flag(element, PropIsValueAvailable, cached) {
		if value, ok := str(element, PropValueValue, cached); ok {
			return clip(value, limit)
		}
	}
	if number, ok := element.Prop(PropRangeValueValue, cached).(float64); ok {
		return formatGeneral(number), true
	}
	if (role == "Document" || role == "Edit") && flag(element, PropIsTextAvailable, cached) && element.HasPattern(PatternText) {
		text, err := element.DocumentText(limit + 1)
		if err != nil {
			return "", false
		}
		return clip(text, limit)
	}
	return "", false
}

func actionsOf(element Element, cached bool) []string {
	actions := []string{}
	if flag(element, PropIsInvokeAvailable, cached) {
		actions = append(actions, "Invoke")
	}
	if flag(element, PropIsToggleAvailable, cached) {
		actions = append(actions, "Toggle")
	}
	if flag(element, PropIsExpandCollapseAvailable, cached) {
		actions = append(actions, "ExpandCollapse")
	}
	if flag(element, PropIsSelectionItemAvailable, cached) {
		actions = append(actions, "SelectionItem")
	}
	if flag(element, PropIsValueAvailable, cached) && !flag(element, PropValueIsReadOnly, cached) {
		actions = append(actions, "Value")
	}
	if flag(element, PropIsRangeValueAvailable, cached) {
		actions = append(actions, "RangeValue")
	}
	return actions
}

// ----- apps and windows -----

type topWindow struct {
	element Element
	pid     int
	handle  int64
}

func (r *request) isFrameHost(pid int) bool {
	name, ok := r.sys.ProcessName(pid)
	return ok && strings.EqualFold(name, "ApplicationFrameHost")
}

// hostedPid: Store apps (Settings, Calculator) draw inside ApplicationFrameHost's window; the app is
// the process inside it.
func (r *request) hostedPid(frame Element, framePid int) int {
	for _, child := range frame.Children(CachePid) {
		if pid, ok := child.Prop(PropProcessID, true).(int); ok && pid != framePid && pid > 0 {
			return pid
		}
	}
	return 0
}

// rootWindows are the top-level windows, each with the app it belongs to.
func (r *request) rootWindows() ([]topWindow, error) {
	root, err := r.sys.Root()
	if err != nil {
		return nil, err
	}
	frameHost := map[int]bool{}
	var windows []topWindow
	for _, element := range root.Children(CacheWindows) {
		pid, ok := element.Prop(PropProcessID, true).(int)
		if !ok {
			continue
		}
		owner := pid
		hosted, known := frameHost[owner]
		if !known {
			hosted = r.isFrameHost(owner)
			frameHost[owner] = hosted
		}
		if hosted {
			owner = r.hostedPid(element, owner)
		}
		if owner <= 0 {
			continue
		}
		var handle int64
		if h, ok := element.Prop(PropNativeWindowHandle, true).(int); ok {
			handle = int64(h)
		}
		windows = append(windows, topWindow{element: element, pid: owner, handle: handle})
	}
	return windows, nil
}

// appWindows are an app's windows, ordered by window handle: indexes stay put when another window
// comes to the front.
func (r *request) appWindows(pid int) ([]topWindow, error) {
	all, err := r.rootWindows()
	if err != nil {
		return nil, err
	}
	var windows []topWindow
	for _, window := range all {
		if window.pid == pid {
			windows = append(windows, window)
		}
	}
	sort.SliceStable(windows, func(a, b int) bool { return windows[a].handle < windows[b].handle })
	return windows, nil
}

func (r *request) foregroundPid() int {
	foreground := r.sys.ForegroundWindow()
	if foreground == 0 {
		return 0
	}
	pid := r.sys.WindowProcessID(foreground)
	if r.isFrameHost(pid) {
		if frame, err := r.sys.ElementFromHandle(foreground); err == nil && frame != nil {
			if hosted := r.hostedPid(frame, pid); hosted > 0 {
				return hosted
			}
		}
	}
	return pid
}

// namesOf is the app's name (its file description, such as "Registry Editor") and its process
// name ("regedit").
func (r *request) namesOf(pid int) [2]string {
	if names, ok := r.names[pid]; ok {
		return names
	}
	processName, _ := r.sys.ProcessName(pid)
	name := processName
	// Apps running as administrator don't let HANNAH read their file details; the process name stays.
	if description, ok := r.sys.FileDescription(pid); ok {
		if clipped, ok := clip(description, 200); ok {
			name = clipped
		}
	}
	names := [2]string{name, processName}
	r.names[pid] = names
	return names
}

func (r *request) appObject(pid, foregroundPid int) *Obj {
	names := r.namesOf(pid)
	return NewObj().Set("name", names[0]).Set("bundleId", names[1]).Set("pid", pid).Set("active", pid == foregroundPid).Set("hidden", false)
}

func visualState(window Element) int {
	if state, ok := window.Prop(PropWindowVisualState, false).(int); ok {
		return state
	}
	return visualNormal
}

func windowTitle(window Element) string {
	if name, err := window.Current(PropName); err == nil {
		if text, ok := name.(string); ok {
			if title, ok := clip(text, 300); ok {
				return title
			}
		}
	}
	return ""
}

func (r *request) windowObject(window topWindow, index int, foreground uintptr) *Obj {
	title := windowTitle(window.element)
	state := visualState(window.element)
	active := foreground != 0 && int64(foreground) == window.handle
	result := NewObj().Set("index", index).Set("title", title).Set("role", "Window").Set("minimized", state == visualMinimized)
	if state == visualMaximized {
		result.Set("maximized", true)
	}
	result.Set("main", active).Set("active", active)
	if state != visualMinimized {
		if frame := frameOf(window.element, false); frame != nil {
			result.Set("frame", frame)
		}
	}
	return result
}

func (r *request) targetPid() (int, error) {
	if value, ok := r.in.Number("pid"); ok {
		pid := csInt(value)
		if !r.sys.ProcessExists(pid) {
			return 0, fail("APP_GONE", "That app isn't running any more.")
		}
		return pid, nil
	}
	foreground := r.foregroundPid()
	if foreground <= 0 {
		return 0, fail("NO_APP", "No app is in front (the desktop may be locked or not interactive).")
	}
	return foreground, nil
}

func focusedIndex(windows []topWindow, foreground uintptr) int {
	for index, window := range windows {
		if foreground != 0 && window.handle == int64(foreground) {
			return index
		}
	}
	for index, window := range windows {
		if visualState(window.element) != visualMinimized {
			return index
		}
	}
	if len(windows) > 0 {
		return 0
	}
	return -1
}

func (r *request) status() (*Obj, error) {
	result := NewObj().Set("platform", "win32").Set("input", true).Set("screenRecording", nil)
	root, err := r.sys.Root()
	if err != nil {
		result.Set("accessibility", false)
		result.Set("reason", "Windows UI Automation isn't answering, so HANNAH can't read app windows ("+err.Error()+").")
		return result, nil
	}
	result.Set("accessibility", root != nil)
	result.Set("interactive", r.sys.ForegroundWindow() != 0)
	if pid := r.foregroundPid(); pid > 0 {
		result.Set("frontmost", r.appObject(pid, pid))
	} else {
		result.Set("frontmost", nil)
	}
	return result, nil
}

func (r *request) running() (*Obj, error) {
	foreground := r.foregroundPid()
	windows, err := r.rootWindows()
	if err != nil {
		return nil, err
	}
	apps := []any{}
	seen := map[int]bool{}
	for _, window := range windows {
		if seen[window.pid] {
			continue
		}
		seen[window.pid] = true
		apps = append(apps, r.appObject(window.pid, foreground))
	}
	return NewObj().Set("apps", apps), nil
}

// ----- observing -----

type pending struct {
	element Element
	path    string
	depth   int
}

func (r *request) look(command string) (*Obj, error) {
	pid, err := r.targetPid()
	if err != nil {
		return nil, err
	}
	foreground := r.sys.ForegroundWindow()
	foregroundPid := r.foregroundPid()
	windows, err := r.appWindows(pid)
	if err != nil {
		return nil, err
	}
	index := focusedIndex(windows, foreground)
	result := NewObj().Set("app", r.appObject(pid, foregroundPid))
	listed := []any{}
	for position, window := range windows {
		listed = append(listed, r.windowObject(window, position, foreground))
	}
	result.Set("windows", listed)
	if index >= 0 {
		result.Set("window", r.windowObject(windows[index], index, foreground))
	}
	if focused, err := r.sys.FocusedElement(); err == nil && focused != nil {
		if owner, err := focused.Current(PropProcessID); err == nil && owner == pid {
			info := NewObj().Set("role", roleOf(focused, false))
			if label, ok := labelOf(focused, false); ok {
				info.Set("label", label)
			}
			if flag(focused, PropIsPassword, false) {
				info.Set("secure", true)
			}
			result.Set("focused", info)
		}
	}
	if command == "observe" && index >= 0 {
		r.observeWindow(windows[index].element, index, result)
	}
	return result, nil
}

func (r *request) observeWindow(window Element, windowIndex int, result *Obj) {
	maxNodes := clampInt(r.in.Integer("maxNodes", 300), 20, 800)
	maxDepth := clampInt(r.in.Integer("maxDepth", 30), 3, 60)
	nodes := []any{}
	var parts, lines []string
	dialogs := []any{}
	errors := []any{}
	truncated := false
	visited := 0
	stack := []pending{{element: window, path: fmt.Sprint(windowIndex), depth: 0}}
	for len(stack) > 0 {
		item := stack[len(stack)-1]
		stack = stack[:len(stack)-1]
		visited++
		if visited > maxNodes*6 || len(nodes) >= maxNodes || r.sys.Now().After(r.deadline) {
			truncated = true
			break
		}
		element := item.element
		cached := item.depth > 0
		secure := flag(element, PropIsPassword, cached)
		if item.depth > 0 {
			role := roleOf(element, true)
			isText := contains(textRoles, role)
			name, hasName := labelOf(element, true)
			limit := 200
			if isText {
				limit = 600
			}
			value, hasValue := valueOf(element, role, true, limit)
			actions := actionsOf(element, true)
			frame := frameOf(element, true)
			showing := frame != nil && !flag(element, PropIsOffscreen, true)
			enabled := flag(element, PropIsEnabled, true)
			interesting := showing && (len(actions) > 0 || contains(inputRoles, role) || hasName || hasValue || contains(interestingRoles, role))
			if interesting {
				node := NewObj().Set("path", item.path).Set("role", role)
				if hasName {
					node.Set("label", name)
				}
				if hasValue {
					node.Set("value", value)
				}
				if help, ok := clipProp(element, PropHelpText, true, 200); ok && (!hasName || help != name) {
					node.Set("description", help)
				}
				if secure {
					node.Set("secure", true)
				}
				if len(actions) > 0 {
					node.Set("actions", actions)
				}
				if !enabled {
					node.Set("enabled", false)
				}
				if flag(element, PropHasKeyboardFocus, true) {
					node.Set("focused", true)
				}
				toggle, isToggle := element.Prop(PropToggleState, true).(int)
				if flag(element, PropSelectionItemIsSelected, true) || (isToggle && toggle == toggleOn) {
					node.Set("selected", true)
				}
				node.Set("frame", frame)
				nodes = append(nodes, node)
				parts = append(parts, item.path+"|"+role+"|"+name+"|"+value+"|"+csBool(enabled))
				if role == "Window" {
					if hasName {
						dialogs = append(dialogs, name)
					} else {
						dialogs = append(dialogs, role)
					}
				}
				for _, candidate := range []struct {
					text string
					ok   bool
				}{{name, hasName}, {value, hasValue}} {
					if !candidate.ok {
						continue
					}
					if isText {
						lines = append(lines, candidate.text)
					}
					if len(errors) < 20 && hasErrorWord(candidate.text) {
						errors = append(errors, utf16Prefix(candidate.text, 300))
					}
				}
			}
		}
		if item.depth < maxDepth && !secure {
			kids := element.Children(CacheElement)
			for position := len(kids) - 1; position >= 0; position-- {
				stack = append(stack, pending{element: kids[position], path: fmt.Sprintf("%s.%d", item.path, position), depth: item.depth + 1})
			}
		}
	}
	var text strings.Builder
	length := 0
	for _, line := range lines {
		lineLength := utf16Len(line)
		if length+lineLength > 8000 {
			break
		}
		text.WriteString(line)
		text.WriteByte('\n')
		length += lineLength + 1
	}
	result.Set("elements", nodes)
	result.Set("text", text.String())
	result.Set("dialogs", dialogs)
	result.Set("errors", errors)
	if truncated {
		result.Set("truncated", true)
	}
	windowValue, _ := result.Get("window")
	parts = append(parts, encodeJSON(windowValue))
	result.Set("fingerprint", fingerprint(parts))
}

// ----- acting on an element -----

func (r *request) resolve(pid int, pathText string) (Element, error) {
	indexes, err := parseElementPath(pathText)
	if err != nil {
		return nil, err
	}
	windows, err := r.appWindows(pid)
	if err != nil {
		return nil, err
	}
	if indexes[0] < 0 || indexes[0] >= len(windows) {
		return nil, fail("CHANGED", "That window isn't there any more. Look at the screen again.")
	}
	element := windows[indexes[0]].element
	if err := r.checkWindowTitle(element); err != nil {
		return nil, err
	}
	for depth := 1; depth < len(indexes); depth++ {
		kids := element.Children(CacheNone)
		if indexes[depth] < 0 || indexes[depth] >= len(kids) {
			return nil, fail("CHANGED", "The interface changed: that element isn't there any more. Look again before acting.")
		}
		element = kids[indexes[depth]]
	}
	return element, nil
}

// checkWindowTitle: the app sends the observed window's title; a window that took its index (one
// opened or closed since) isn't it.
func (r *request) checkWindowTitle(window Element) error {
	expected, ok := r.in.Text("expectWindow")
	if !ok {
		return nil
	}
	title := windowTitle(window)
	if title != expected {
		return fail("CHANGED", "The window HANNAH observed isn't the one there now (\""+title+"\"). Look again before acting.")
	}
	return nil
}

// requireForeground: input goes to whatever is in front. The app checked that before sending the
// request; check again here, right before sending anything.
func (r *request) requireForeground() error {
	value, ok := r.in.Number("pid")
	if !ok {
		return nil
	}
	front := r.foregroundPid()
	if front != csInt(value) {
		return fail("CHANGED", "Another app is in front now, not the one HANNAH observed. Look again before acting.")
	}
	if _, ok := r.in.Text("expectWindow"); !ok {
		return nil
	}
	windows, err := r.appWindows(front)
	if err != nil {
		return err
	}
	index := focusedIndex(windows, r.sys.ForegroundWindow())
	if index < 0 {
		return fail("CHANGED", "The window HANNAH observed isn't in front any more. Look again before acting.")
	}
	return r.checkWindowTitle(windows[index].element)
}

func (r *request) checkExpected(element Element) error {
	expected, ok := r.in["expect"].(map[string]any)
	if !ok {
		return fail("BAD_INPUT", "Say which element you expect (role and label), so HANNAH doesn't act on the wrong one.")
	}
	role := roleOf(element, false)
	if wantedRole, ok := expected["role"].(string); ok && wantedRole != role {
		found := role
		if found == "" {
			found = "different element"
		}
		return fail("CHANGED", "The interface changed: expected a "+wantedRole+" but found a "+found+". Look again before acting.")
	}
	found, _ := labelOf(element, false)
	if wantedLabel, ok := expected["label"].(string); ok && wantedLabel != "" && wantedLabel != found {
		return fail("CHANGED", "The interface changed: expected \""+wantedLabel+"\" but found \""+found+"\". Look again before acting.")
	}
	if !flag(element, PropIsEnabled, false) {
		return fail("DISABLED", "That element is disabled right now.")
	}
	return nil
}

// invokeWithTimeout: Invoke can wait for as long as a dialog it opened stays open; don't let that hang HANNAH.
func invokeWithTimeout(element Element) (string, error) {
	finished, err := element.Invoke(3 * time.Second)
	if !finished {
		return "Invoke (the app is still handling it; it may be showing a dialog)", nil
	}
	if err != nil {
		if isNotAvailable(err) {
			return "", fail("CHANGED", "The interface changed: that element went away. Look again before acting.")
		}
		return "", fail("ACTION_FAILED", "The app refused to press it ("+err.Error()+").")
	}
	return "Invoke", nil
}

func currentBool(element Element, id PropID) (bool, error) {
	v, err := element.Current(id)
	b, _ := v.(bool)
	return b, err
}

func currentNumber(element Element, id PropID) (float64, error) {
	v, err := element.Current(id)
	switch n := v.(type) {
	case float64:
		return n, err
	case int:
		return float64(n), err
	}
	return 0, err
}

func (r *request) actOnElement(command string) (*Obj, error) {
	pid, err := r.targetPid()
	if err != nil {
		return nil, err
	}
	pathText, _ := r.in.Text("path")
	if pathText == "" {
		return nil, fail("BAD_INPUT", "Give the element's path from the last observation.")
	}
	element, err := r.resolve(pid, pathText)
	if err != nil {
		return nil, err
	}
	if err := r.checkExpected(element); err != nil {
		return nil, err
	}
	role := roleOf(element, false)
	if role == "" {
		role = "element"
	}
	secure := flag(element, PropIsPassword, false)
	result, err := r.elementAction(command, element, role, secure)
	if err != nil {
		if _, ok := err.(*HelperError); ok {
			return nil, err
		}
		if isNotAvailable(err) {
			return nil, fail("CHANGED", "The interface changed: that element went away. Look again before acting.")
		}
		if isInvalidOperation(err) {
			return nil, fail("ACTION_FAILED", "The app refused it ("+err.Error()+").")
		}
		return nil, err
	}
	return result, nil
}

func (r *request) elementAction(command string, element Element, role string, secure bool) (*Obj, error) {
	result := NewObj()
	switch command {
	case "press":
		switch {
		case element.HasPattern(PatternInvoke):
			action, err := invokeWithTimeout(element)
			if err != nil {
				return nil, err
			}
			result.Set("action", action)
		case element.HasPattern(PatternToggle):
			if err := element.Toggle(); err != nil {
				return nil, err
			}
			result.Set("action", "Toggle")
		case element.HasPattern(PatternSelectionItem):
			if err := element.Select(); err != nil {
				return nil, err
			}
			result.Set("action", "Select")
		case element.HasPattern(PatternExpandCollapse):
			state, err := element.Current(PropExpandCollapseState)
			if err != nil {
				return nil, err
			}
			if state == expandCollapsed {
				if err := element.Expand(); err != nil {
					return nil, err
				}
				result.Set("action", "Expand")
			} else {
				if err := element.Collapse(); err != nil {
					return nil, err
				}
				result.Set("action", "Collapse")
			}
		default:
			return nil, fail("NO_ACTION", "That "+role+" can't be pressed through UI Automation; use a click at its position instead.")
		}
		return result, nil
	case "show-menu":
		if !element.HasPattern(PatternExpandCollapse) {
			return nil, fail("ACTION_FAILED", "That element has no menu UI Automation can open; use a right-click at its position instead.")
		}
		if err := element.Expand(); err != nil {
			return nil, err
		}
		return result.Set("action", "Expand"), nil
	case "increment", "decrement":
		if !element.HasPattern(PatternRangeValue) {
			return nil, fail("ACTION_FAILED", "That element can't be changed that way.")
		}
		readOnly, err := currentBool(element, PropRangeValueIsReadOnly)
		if err != nil {
			return nil, err
		}
		if readOnly {
			return nil, fail("ACTION_FAILED", "That element can't be changed that way.")
		}
		step, err := currentNumber(element, PropRangeValueSmallChange)
		if err != nil {
			return nil, err
		}
		if !(step > 0) {
			step = 1
		}
		value, err := currentNumber(element, PropRangeValueValue)
		if err != nil {
			return nil, err
		}
		target := value - step
		if command == "increment" {
			target = value + step
		}
		minimum, err := currentNumber(element, PropRangeValueMinimum)
		if err != nil {
			return nil, err
		}
		maximum, err := currentNumber(element, PropRangeValueMaximum)
		if err != nil {
			return nil, err
		}
		if maximum > minimum {
			target = max(minimum, min(maximum, target))
		}
		if err := element.SetRangeValue(target); err != nil {
			return nil, err
		}
		now, err := currentNumber(element, PropRangeValueValue)
		if err != nil {
			return nil, err
		}
		return result.Set("value", formatGeneral(now)), nil
	case "focus":
		if err := element.SetFocus(); err != nil {
			return nil, err
		}
		r.sys.Sleep(50 * time.Millisecond)
		return result.Set("focused", flag(element, PropHasKeyboardFocus, false)), nil
	case "set-value":
		if secure {
			return nil, fail("SECURE_FIELD", "HANNAH never types into password fields.")
		}
		value, ok := r.in.Text("value")
		if !ok {
			return nil, fail("BAD_INPUT", "Give the text to put in the field.")
		}
		notSettable := fail("NOT_SETTABLE", "That "+role+" doesn't accept text through UI Automation; focus it and type instead.")
		if !element.HasPattern(PatternValue) {
			return nil, notSettable
		}
		readOnly, err := currentBool(element, PropValueIsReadOnly)
		if err != nil {
			return nil, err
		}
		if readOnly {
			return nil, notSettable
		}
		if err := element.SetValue(value); err != nil {
			return nil, err
		}
		shown, _ := valueOf(element, role, false, 400)
		return result.Set("value", shown), nil
	default: // select-text
		if secure {
			return nil, fail("SECURE_FIELD", "HANNAH never touches password fields.")
		}
		if !element.HasPattern(PatternText) {
			return nil, fail("ACTION_FAILED", "That element's text can't be selected.")
		}
		location := max(0, r.in.Integer("location", 0))
		length := max(0, r.in.Integer("length", 0))
		selected, err := element.SelectText(location, length, 401)
		if err != nil {
			return nil, err
		}
		shown, _ := clip(selected, 400)
		return result.Set("selected", shown), nil
	}
}

// ----- keyboard and mouse (SendInput, as a real device sends them) -----

func (r *request) send(inputs []InputEvent) error {
	if len(inputs) == 0 {
		return nil
	}
	sent, lastError := r.sys.SendInput(inputs)
	if sent != len(inputs) {
		return fail("INPUT_BLOCKED", fmt.Sprintf("Windows didn't accept the input (error %d). A secure screen (a UAC prompt or the lock screen) may be up, or the desktop isn't interactive.", lastError))
	}
	return nil
}

func (r *request) screen() Screen {
	s := r.sys.VirtualScreen()
	return Screen{Left: s.Left, Top: s.Top, Width: max(1, s.Width), Height: max(1, s.Height)}
}

func (r *request) screenPoint(prefix string) ([2]float64, error) {
	xKey, yKey := "x", "y"
	if prefix != "" {
		xKey, yKey = prefix+"X", prefix+"Y"
	}
	x, okX := r.in.Number(xKey)
	y, okY := r.in.Number(yKey)
	if !okX || !okY {
		return [2]float64{}, fail("BAD_INPUT", "Give x and y in screen pixels.")
	}
	if !onScreen(r.screen(), x, y) {
		return [2]float64{}, fail("OFF_SCREEN", "That point is off the screen.")
	}
	return [2]float64{x, y}, nil
}

func (r *request) moveTo(x, y float64) InputEvent {
	dx, dy := absolutePoint(r.screen(), x, y)
	return mouseInput(dx, dy, 0, mouseMove|mouseAbsolute|mouseVirtualDesk)
}

func pointObject(point [2]float64) *Obj {
	return NewObj().Set("x", point[0]).Set("y", point[1])
}

func (r *request) click() (*Obj, error) {
	if err := r.requireForeground(); err != nil {
		return nil, err
	}
	at, err := r.screenPoint("")
	if err != nil {
		return nil, err
	}
	button, _ := r.in.Text("button")
	right := button == "right"
	count := clampInt(r.in.Integer("count", 1), 1, 3)
	if err := r.send([]InputEvent{r.moveTo(at[0], at[1])}); err != nil {
		return nil, err
	}
	r.sys.Sleep(40 * time.Millisecond)
	down, up := uint32(mouseLeftDown), uint32(mouseLeftUp)
	if right {
		down, up = mouseRightDown, mouseRightUp
	}
	for i := 0; i < count; i++ {
		if err := r.send([]InputEvent{mouseInput(0, 0, 0, down), mouseInput(0, 0, 0, up)}); err != nil {
			return nil, err
		}
		r.sys.Sleep(60 * time.Millisecond)
	}
	result := pointObject(at)
	if right {
		result.Set("button", "right")
	} else {
		result.Set("button", "left")
	}
	return result.Set("count", count), nil
}

func (r *request) drag() (*Obj, error) {
	if err := r.requireForeground(); err != nil {
		return nil, err
	}
	from, err := r.screenPoint("from")
	if err != nil {
		return nil, err
	}
	to, err := r.screenPoint("to")
	if err != nil {
		return nil, err
	}
	if err := r.send([]InputEvent{r.moveTo(from[0], from[1])}); err != nil {
		return nil, err
	}
	r.sys.Sleep(40 * time.Millisecond)
	if err := r.send([]InputEvent{mouseInput(0, 0, 0, mouseLeftDown)}); err != nil {
		return nil, err
	}
	const steps = 20
	for step := 1; step <= steps; step++ {
		t := float64(step) / steps
		if err := r.send([]InputEvent{r.moveTo(from[0]+(to[0]-from[0])*t, from[1]+(to[1]-from[1])*t)}); err != nil {
			return nil, err
		}
		r.sys.Sleep(15 * time.Millisecond)
	}
	if err := r.send([]InputEvent{mouseInput(0, 0, 0, mouseLeftUp)}); err != nil {
		return nil, err
	}
	return NewObj().Set("from", pointObject(from)).Set("to", pointObject(to)), nil
}

func (r *request) scroll() (*Obj, error) {
	if err := r.requireForeground(); err != nil {
		return nil, err
	}
	if _, ok := r.in.Number("x"); ok {
		at, err := r.screenPoint("")
		if err != nil {
			return nil, err
		}
		if err := r.send([]InputEvent{r.moveTo(at[0], at[1])}); err != nil {
			return nil, err
		}
		r.sys.Sleep(30 * time.Millisecond)
	}
	dy := clampInt(r.in.Integer("dy", 0), -50, 50)
	dx := clampInt(r.in.Integer("dx", 0), -50, 50)
	// One unit is one wheel notch. As on macOS: positive dy scrolls up, positive dx scrolls left.
	var inputs []InputEvent
	if dy != 0 {
		inputs = append(inputs, mouseInput(0, 0, int32(dy*120), mouseWheel))
	}
	if dx != 0 {
		inputs = append(inputs, mouseInput(0, 0, int32(-dx*120), mouseHWheel))
	}
	if err := r.send(inputs); err != nil {
		return nil, err
	}
	return NewObj().Set("dx", dx).Set("dy", dy), nil
}

func (r *request) focusedIsSecure() bool {
	focused, err := r.sys.FocusedElement()
	return err == nil && focused != nil && flag(focused, PropIsPassword, false)
}

func (r *request) typeText() (*Obj, error) {
	if r.focusedIsSecure() {
		return nil, fail("SECURE_FIELD", "The focused field is a password field. HANNAH never types passwords.")
	}
	value, _ := r.in.Text("text")
	if value == "" {
		return nil, fail("BAD_INPUT", "Give the text to type.")
	}
	if err := r.requireForeground(); err != nil {
		return nil, err
	}
	window := r.sys.ForegroundWindow()
	for _, chunk := range planTyping(value) {
		done := chunk.Typed - len(chunk.Inputs)/2
		// Keys go to whatever is in front: if that changed mid-way, stop instead of typing into another window.
		if r.sys.ForegroundWindow() != window {
			return nil, fail("CHANGED", fmt.Sprintf("The window in front changed while HANNAH was typing; she stopped after %d characters.", done))
		}
		if r.sys.Now().After(r.deadline) {
			return nil, fail("TIMEOUT", fmt.Sprintf("Typing took too long; HANNAH stopped after %d characters.", done))
		}
		if err := r.send(chunk.Inputs); err != nil {
			return nil, err
		}
		r.sys.Sleep(12 * time.Millisecond)
	}
	return NewObj().Set("typed", utf16Len(value)), nil
}

func (r *request) key() (*Obj, error) {
	text, _ := r.in.Text("key")
	name := strings.ToLower(text)
	code, err := keyCode(name)
	if err != nil {
		return nil, err
	}
	names := []string{}
	var modifiers []uint16
	if listed, ok := r.in["modifiers"].([]any); ok {
		for _, item := range listed {
			modifier := csString(item)
			vk, err := modifierKey(modifier)
			if err != nil {
				return nil, err
			}
			modifiers = append(modifiers, vk)
			names = append(names, modifier)
		}
	}
	if err := r.requireForeground(); err != nil {
		return nil, err
	}
	var inputs []InputEvent
	for _, modifier := range modifiers {
		inputs = append(inputs, virtualKey(modifier, false, r.sys.MapVirtualKey))
	}
	inputs = append(inputs, virtualKey(code, false, r.sys.MapVirtualKey), virtualKey(code, true, r.sys.MapVirtualKey))
	for index := len(modifiers) - 1; index >= 0; index-- {
		inputs = append(inputs, virtualKey(modifiers[index], true, r.sys.MapVirtualKey))
	}
	if err := r.send(inputs); err != nil {
		return nil, err
	}
	return NewObj().Set("key", name).Set("modifiers", names), nil
}

// csString is C#'s Convert.ToString of a JSON value.
func csString(value any) string {
	switch v := value.(type) {
	case nil:
		return ""
	case string:
		return v
	case bool:
		return csBool(v)
	default:
		return fmt.Sprint(v)
	}
}

// ----- apps and windows -----

// bringToFront brings a window to the front. Windows lets a background process do that only in
// some cases: report what happened.
func (r *request) bringToFront(window topWindow) bool {
	handle := uintptr(window.handle)
	if window.element.HasPattern(PatternWindow) {
		if state, err := window.element.Current(PropWindowVisualState); err == nil && state == visualMinimized {
			_ = window.element.SetVisualState(visualNormal)
		}
	}
	if handle != 0 {
		r.sys.ForceForeground(handle)
	}
	_ = window.element.SetFocus()
	r.sys.Sleep(250 * time.Millisecond)
	return handle != 0 && r.sys.ForegroundWindow() == handle
}

func (r *request) activate() (*Obj, error) {
	pid, err := r.targetPid()
	if err != nil {
		return nil, err
	}
	windows, err := r.appWindows(pid)
	if err != nil {
		return nil, err
	}
	if len(windows) == 0 {
		return nil, fail("NO_WINDOW", "That app has no window to bring to the front.")
	}
	index := focusedIndex(windows, r.sys.ForegroundWindow())
	r.bringToFront(windows[max(0, index)])
	foreground := r.foregroundPid()
	return NewObj().Set("app", r.appObject(pid, foreground)).Set("frontmost", foreground == pid), nil
}

func (r *request) quit() (*Obj, error) {
	pid, err := r.targetPid()
	if err != nil {
		return nil, err
	}
	// File Explorer is also the desktop and the taskbar: asking it to close opens Shut Down Windows.
	if strings.EqualFold(r.namesOf(pid)[1], "explorer") {
		return nil, fail("REFUSED", "File Explorer is also the Windows desktop and taskbar, so HANNAH doesn't quit it. Close its folder windows instead.")
	}
	// A close request, like clicking X: the app can still ask to save. Never a kill.
	asked := r.sys.CloseMainWindow(pid)
	if !asked {
		windows, err := r.appWindows(pid)
		if err != nil {
			return nil, err
		}
		for _, window := range windows {
			if window.element.HasPattern(PatternWindow) && window.element.Close() == nil {
				asked = true
			}
		}
	}
	if !asked {
		return nil, fail("ACTION_FAILED", "The app didn't accept the request to close.")
	}
	return NewObj().Set("app", r.appObject(pid, r.foregroundPid())), nil
}

func (r *request) windowCommand() (*Obj, error) {
	pid, err := r.targetPid()
	if err != nil {
		return nil, err
	}
	windows, err := r.appWindows(pid)
	if err != nil {
		return nil, err
	}
	index := r.in.Integer("index", focusedIndex(windows, r.sys.ForegroundWindow()))
	if index < 0 || index >= len(windows) {
		return nil, fail("CHANGED", "That window isn't there any more.")
	}
	window := windows[index]
	title := windowTitle(window.element)
	if expectTitle, ok := r.in.Text("expectTitle"); ok && expectTitle != title {
		return nil, fail("CHANGED", "That window's title changed. Look again before acting.")
	}
	action, _ := r.in.Text("action")
	if err := r.windowAction(window, action); err != nil {
		if _, ok := err.(*HelperError); !ok && isInvalidOperation(err) {
			return nil, fail("ACTION_FAILED", "Windows refused it ("+err.Error()+").")
		}
		return nil, err
	}
	r.sys.Sleep(300 * time.Millisecond)
	foreground := r.sys.ForegroundWindow()
	after, err := r.appWindows(pid)
	if err != nil {
		return nil, err
	}
	listed := []any{}
	for position, item := range after {
		listed = append(listed, r.windowObject(item, position, foreground))
	}
	return NewObj().Set("windows", listed), nil
}

func (r *request) windowAction(window topWindow, action string) error {
	element := window.element
	hasPattern := element.HasPattern(PatternWindow)
	switch action {
	case "raise":
		if !r.bringToFront(window) {
			return fail("ACTION_FAILED", "Windows didn't let HANNAH bring that window to the front.")
		}
	case "minimize":
		if !hasPattern {
			return fail("ACTION_FAILED", "That window can't be minimized.")
		}
		canMinimize, err := currentBool(element, PropWindowCanMinimize)
		if err != nil {
			return err
		}
		if !canMinimize {
			return fail("ACTION_FAILED", "That window can't be minimized.")
		}
		return element.SetVisualState(visualMinimized)
	case "restore":
		if !hasPattern {
			return fail("ACTION_FAILED", "That window can't be restored.")
		}
		return element.SetVisualState(visualNormal)
	case "fullscreen":
		// Windows has no general full screen for other apps' windows; maximizing is the closest.
		on, isBool := r.in["on"].(bool)
		wanted := !(isBool && !on)
		if !hasPattern {
			return fail("ACTION_FAILED", "That window can't be maximized.")
		}
		if wanted {
			canMaximize, err := currentBool(element, PropWindowCanMaximize)
			if err != nil {
				return err
			}
			if !canMaximize {
				return fail("ACTION_FAILED", "That window can't be maximized.")
			}
			return element.SetVisualState(visualMaximized)
		}
		return element.SetVisualState(visualNormal)
	case "close":
		if !hasPattern {
			return fail("ACTION_FAILED", "That window has no close button HANNAH can press.")
		}
		return element.Close()
	case "move", "resize":
		if !element.HasPattern(PatternTransform) {
			return fail("ACTION_FAILED", "That window can't be moved or resized.")
		}
		if hasPattern {
			state, err := element.Current(PropWindowVisualState)
			if err != nil {
				return err
			}
			if state != visualNormal {
				if err := element.SetVisualState(visualNormal); err != nil {
					return err
				}
			}
		}
		x, okX := r.in.Number("x")
		y, okY := r.in.Number("y")
		width, okW := r.in.Number("width")
		height, okH := r.in.Number("height")
		if okX && okY {
			canMove, err := currentBool(element, PropTransformCanMove)
			if err != nil {
				return err
			}
			if !canMove {
				return fail("ACTION_FAILED", "That window can't be moved.")
			}
			if err := element.Move(x, y); err != nil {
				return err
			}
		}
		if okW && okH {
			canResize, err := currentBool(element, PropTransformCanResize)
			if err != nil {
				return err
			}
			if !canResize {
				return fail("ACTION_FAILED", "That window can't be resized.")
			}
			if err := element.Resize(max(100, width), max(80, height)); err != nil {
				return err
			}
		}
	default:
		return fail("BAD_INPUT", "A window action is raise, minimize, restore, fullscreen, close, move or resize.")
	}
	return nil
}
