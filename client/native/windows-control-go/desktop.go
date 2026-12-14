package main

// What the commands need from Windows, as two interfaces: System (windows, processes, input) and
// Element (one UI Automation element). desktop_windows.go and uia_windows.go implement them with
// user32 and IUIAutomation; the tests implement them with a small fake desktop, so every command,
// answer and refusal is checked on any OS.

import "time"

// PropID is a UI Automation property id (UIA_*PropertyId).
type PropID int32

const (
	PropBoundingRectangle         PropID = 30001
	PropProcessID                 PropID = 30002
	PropControlType               PropID = 30003
	PropName                      PropID = 30005
	PropHasKeyboardFocus          PropID = 30008
	PropIsEnabled                 PropID = 30010
	PropHelpText                  PropID = 30013
	PropLabeledBy                 PropID = 30018
	PropIsPassword                PropID = 30019
	PropNativeWindowHandle        PropID = 30020
	PropIsOffscreen               PropID = 30022
	PropIsExpandCollapseAvailable PropID = 30028
	PropIsInvokeAvailable         PropID = 30031
	PropIsRangeValueAvailable     PropID = 30033
	PropIsSelectionItemAvailable  PropID = 30036
	PropIsTextAvailable           PropID = 30040
	PropIsToggleAvailable         PropID = 30041
	PropIsValueAvailable          PropID = 30043
	PropValueValue                PropID = 30045
	PropValueIsReadOnly           PropID = 30046
	PropRangeValueValue           PropID = 30047
	PropRangeValueIsReadOnly      PropID = 30048
	PropRangeValueMinimum         PropID = 30049
	PropRangeValueMaximum         PropID = 30050
	PropRangeValueSmallChange     PropID = 30052
	PropExpandCollapseState       PropID = 30070
	PropWindowCanMaximize         PropID = 30073
	PropWindowCanMinimize         PropID = 30074
	PropWindowVisualState         PropID = 30075
	PropSelectionItemIsSelected   PropID = 30079
	PropToggleState               PropID = 30086
	PropTransformCanMove          PropID = 30087
	PropTransformCanResize        PropID = 30088
)

// PatternID is a UI Automation control pattern id (UIA_*PatternId).
type PatternID int32

const (
	PatternInvoke         PatternID = 10000
	PatternValue          PatternID = 10002
	PatternRangeValue     PatternID = 10003
	PatternExpandCollapse PatternID = 10005
	PatternWindow         PatternID = 10009
	PatternSelectionItem  PatternID = 10010
	PatternText           PatternID = 10014
	PatternToggle         PatternID = 10015
	PatternTransform      PatternID = 10016
)

// Enum values the commands compare against.
const (
	visualNormal    = 0
	visualMaximized = 1
	visualMinimized = 2

	toggleOn = 1

	expandCollapsed = 0
)

// CacheKind is which properties a child walk fetches in the same cross-process call.
type CacheKind int

const (
	CacheNone    CacheKind = iota // nothing cached (Resolve walks the live tree)
	CacheWindows                  // process id, window handle and name (the top-level windows)
	CachePid                      // process id (the app inside an ApplicationFrameHost window)
	CacheElement                  // everything observe reads (elementCacheProps)
)

// The properties an observation reads from each element, fetched in one go.
var elementCacheProps = []PropID{
	PropName, PropControlType, PropIsEnabled, PropHasKeyboardFocus, PropIsPassword, PropBoundingRectangle,
	PropIsOffscreen, PropHelpText, PropLabeledBy, PropProcessID, PropNativeWindowHandle,
	PropIsInvokeAvailable, PropIsToggleAvailable, PropIsExpandCollapseAvailable, PropIsSelectionItemAvailable,
	PropIsValueAvailable, PropIsRangeValueAvailable, PropIsTextAvailable,
	PropValueValue, PropValueIsReadOnly, PropToggleState, PropSelectionItemIsSelected, PropRangeValueValue,
}

// Rect is a bounding rectangle in physical screen pixels.
type Rect struct{ X, Y, Width, Height float64 }

// Element is one UI Automation element. Property values are string, bool, int, float64, Rect or
// Element; nil when the element doesn't support the property.
type Element interface {
	// Prop reads a property, from the cache the element was fetched with (cached) or from the app;
	// nil when it isn't supported or can't be read. Never fails.
	Prop(id PropID, cached bool) any
	// Current reads a property from the app, with the error when that fails.
	Current(id PropID) (any, error)
	// Children are the element's children in the control view (stops quietly if the element goes away).
	Children(cache CacheKind) []Element
	// HasPattern says whether the element supports a control pattern now.
	HasPattern(pattern PatternID) bool

	// Invoke presses it (Invoke pattern), waiting at most wait: finished is false when the app was
	// still handling it then (it may be showing a dialog).
	Invoke(wait time.Duration) (finished bool, err error)
	Toggle() error
	Select() error
	Expand() error
	Collapse() error
	SetValue(text string) error
	SetRangeValue(value float64) error
	// DocumentText is the text pattern's document text, at most max characters.
	DocumentText(max int) (string, error)
	// SelectText selects length characters from location and returns the selection (at most max).
	SelectText(location, length, max int) (string, error)
	SetFocus() error
	SetVisualState(state int) error
	Close() error
	Move(x, y float64) error
	Resize(width, height float64) error
}

// System is the rest of Windows the commands use.
type System interface {
	// BeginRequest and EndRequest bracket each request: what one request fetched (UI Automation
	// elements, the process list) is released and never reused by the next.
	BeginRequest()
	EndRequest()

	Root() (Element, error)
	ElementFromHandle(hwnd uintptr) (Element, error)
	FocusedElement() (Element, error)

	ForegroundWindow() uintptr
	WindowProcessID(hwnd uintptr) int
	// ForceForeground asks Windows to bring a window to the front (SetForegroundWindow, then with
	// the foreground thread's input attached if Windows refused).
	ForceForeground(hwnd uintptr)

	ProcessExists(pid int) bool
	// ProcessName is the process's name without .exe ("notepad"); FileDescription its file
	// description ("Notepad"), which apps running as administrator don't let HANNAH read.
	ProcessName(pid int) (string, bool)
	FileDescription(pid int) (string, bool)
	// CloseMainWindow posts WM_CLOSE to the process's main window, like .NET's Process.CloseMainWindow.
	CloseMainWindow(pid int) bool

	VirtualScreen() Screen
	// SendInput sends input events; it returns how many Windows accepted and the last error.
	SendInput(events []InputEvent) (sent int, lastError uint32)
	MapVirtualKey(vk uint16) uint16
	// DoubleArguments says whether COM methods taking a double can be called (not on Windows on Arm).
	DoubleArguments() bool

	Sleep(d time.Duration)
	Now() time.Time
}
