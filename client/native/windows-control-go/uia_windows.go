//go:build windows

package main

// UI Automation through its COM API (IUIAutomation, UIAutomationCore.dll), the same tree and
// patterns .NET's System.Windows.Automation reads for the PowerShell helper. Vtable indexes are
// the method's position in UIAutomationClient.h, IUnknown's three included.

import (
	"runtime"
	"syscall"
	"time"
	"unsafe"

	"golang.org/x/sys/windows"
)

var (
	clsidCUIAutomation8 = windows.GUID{Data1: 0xe22ad333, Data2: 0xb25f, Data3: 0x460c, Data4: [8]byte{0x83, 0xd0, 0x05, 0x81, 0x10, 0x73, 0x95, 0xc9}}
	clsidCUIAutomation  = windows.GUID{Data1: 0xff48dba4, Data2: 0x60ef, Data3: 0x4201, Data4: [8]byte{0xaa, 0x87, 0x54, 0x10, 0x3e, 0xef, 0x59, 0x4e}}
	iidIUIAutomation    = windows.GUID{Data1: 0x30cbe57d, Data2: 0xd9d0, Data3: 0x452a, Data4: [8]byte{0xab, 0x13, 0x7a, 0xc5, 0xac, 0x48, 0x25, 0xee}}

	// The control pattern interfaces, by pattern id.
	patternIIDs = map[PatternID]windows.GUID{
		PatternInvoke:         {Data1: 0xfb377fbe, Data2: 0x8ea6, Data3: 0x46d5, Data4: [8]byte{0x9c, 0x73, 0x64, 0x99, 0x64, 0x2d, 0x30, 0x59}},
		PatternValue:          {Data1: 0xa94cd8b1, Data2: 0x0844, Data3: 0x4cd6, Data4: [8]byte{0x9d, 0x2d, 0x64, 0x05, 0x37, 0xab, 0x39, 0xe9}},
		PatternRangeValue:     {Data1: 0x59213f4f, Data2: 0x7346, Data3: 0x49e5, Data4: [8]byte{0xb1, 0x20, 0x80, 0x55, 0x59, 0x87, 0xa1, 0x48}},
		PatternExpandCollapse: {Data1: 0x619be086, Data2: 0x1f4e, Data3: 0x4ee4, Data4: [8]byte{0xba, 0xfa, 0x21, 0x01, 0x28, 0x73, 0x87, 0x30}},
		PatternWindow:         {Data1: 0x0faef453, Data2: 0x9208, Data3: 0x43ef, Data4: [8]byte{0xbb, 0xb2, 0x3b, 0x48, 0x51, 0x77, 0x86, 0x4f}},
		PatternSelectionItem:  {Data1: 0xa8efa66a, Data2: 0x0fda, Data3: 0x421a, Data4: [8]byte{0x91, 0x94, 0x38, 0x02, 0x1f, 0x35, 0x78, 0xea}},
		PatternText:           {Data1: 0x32eba289, Data2: 0x3583, Data3: 0x42c9, Data4: [8]byte{0x9c, 0x59, 0x3b, 0x6d, 0x9a, 0x1e, 0x9b, 0x6a}},
		PatternToggle:         {Data1: 0x94cf8058, Data2: 0x9b8d, Data3: 0x4ab9, Data4: [8]byte{0x8b, 0xfd, 0x4c, 0xd0, 0xa3, 0x3c, 0x8c, 0x70}},
		PatternTransform:      {Data1: 0xa9b55844, Data2: 0xa55d, Data3: 0x4ef0, Data4: [8]byte{0x92, 0x6d, 0x56, 0x9c, 0x16, 0xff, 0x89, 0xbb}},
	}
)

// Vtable indexes.
const (
	// IUIAutomation
	uiaGetRootElement             = 5
	uiaElementFromHandle          = 6
	uiaGetFocusedElement          = 8
	uiaGetControlViewWalker       = 14
	uiaGetControlViewCondition    = 18
	uiaCreateCacheRequest         = 20
	uiaGetReservedNotSupportedVal = 54

	// IUIAutomationElement
	elSetFocus                  = 3
	elGetCurrentPropertyValueEx = 11
	elGetCachedPropertyValueEx  = 13
	elGetCurrentPatternAs       = 14

	// IUIAutomationTreeWalker
	walkGetFirstChild            = 4
	walkGetNextSibling           = 6
	walkGetFirstChildBuildCache  = 10
	walkGetNextSiblingBuildCache = 12

	// IUIAutomationCacheRequest
	cacheAddProperty   = 3
	cachePutTreeFilter = 9

	// Patterns: the first method after IUnknown's is Invoke, Toggle, Select, Expand, SetValue
	// (Value and RangeValue), Close (Window), Move (Transform).
	patternFirstMethod     = 3
	expandCollapseCollapse = 4
	windowSetVisualState   = 5
	transformResize        = 4
	textGetDocumentRange   = 7

	// IUIAutomationTextRange
	rangeClone               = 3
	rangeGetText             = 12
	rangeMove                = 13
	rangeMoveEndpointByUnit  = 14
	rangeMoveEndpointByRange = 15
	rangeSelect              = 16

	textUnitCharacter = 0
	endpointStart     = 0
	endpointEnd       = 1
)

// automation is the process's IUIAutomation and what it made once: the control view walker, its
// condition, the cache requests. Elements fetched during a request are released when it ends.
type automation struct {
	uia          *comObject
	walker       *comObject
	controlView  *comObject
	notSupported *comObject
	caches       map[CacheKind]*comObject
	arena        []*comObject
}

func newAutomation() (*automation, error) {
	a := &automation{caches: map[CacheKind]*comObject{}}
	var uia *comObject
	var err error
	for _, clsid := range []*windows.GUID{&clsidCUIAutomation8, &clsidCUIAutomation} {
		r, _, _ := procCoCreateInstance.Call(uintptr(unsafe.Pointer(clsid)), 0, 1 /* CLSCTX_INPROC_SERVER */, uintptr(unsafe.Pointer(&iidIUIAutomation)), uintptr(unsafe.Pointer(&uia)))
		if err = hresultError(uint32(r)); err == nil && uia != nil {
			break
		}
	}
	if err != nil {
		return nil, err
	}
	a.uia = uia
	if err := uia.call(uiaGetControlViewWalker, uintptr(unsafe.Pointer(&a.walker))); err != nil {
		return nil, err
	}
	if err := uia.call(uiaGetControlViewCondition, uintptr(unsafe.Pointer(&a.controlView))); err != nil {
		return nil, err
	}
	_ = uia.call(uiaGetReservedNotSupportedVal, uintptr(unsafe.Pointer(&a.notSupported)))
	lists := map[CacheKind][]PropID{
		CacheWindows: {PropProcessID, PropNativeWindowHandle, PropName},
		CachePid:     {PropProcessID},
		CacheElement: elementCacheProps,
	}
	for kind, properties := range lists {
		var request *comObject
		if err := uia.call(uiaCreateCacheRequest, uintptr(unsafe.Pointer(&request))); err != nil {
			return nil, err
		}
		if err := request.call(cachePutTreeFilter, uintptr(unsafe.Pointer(a.controlView))); err != nil {
			return nil, err
		}
		for _, property := range properties {
			if err := request.call(cacheAddProperty, uintptr(property)); err != nil {
				return nil, err
			}
		}
		a.caches[kind] = request
	}
	return a, nil
}

// keep puts an element in this request's arena and wraps it.
func (a *automation) keep(object *comObject) *element {
	a.arena = append(a.arena, object)
	return &element{a: a, obj: object}
}

func (a *automation) releaseAll() {
	for _, object := range a.arena {
		object.Release()
	}
	a.arena = nil
}

// wrap turns a VARIANT's IUnknown into an element (LabeledBy), or nil (not supported, or not an element).
func (a *automation) wrap(unknown *comObject) any {
	if unknown == a.notSupported {
		return nil
	}
	object, err := unknown.queryInterface(&iidIUIAutomationElement)
	if err != nil || object == nil {
		return nil
	}
	return Element(a.keep(object))
}

// found wraps an element out-parameter.
func (a *automation) found(out *comObject, err error) (Element, error) {
	if err != nil {
		return nil, err
	}
	if out == nil {
		return nil, &UIAError{HResult: 0x80040201, Message: "The element is not available."}
	}
	return a.keep(out), nil
}

// Each out-parameter's address is converted in call's own argument list, so the compiler keeps it
// on the heap for the call (//go:uintptrescapes).

func (a *automation) Root() (Element, error) {
	var out *comObject
	err := a.uia.call(uiaGetRootElement, uintptr(unsafe.Pointer(&out)))
	return a.found(out, err)
}

func (a *automation) ElementFromHandle(hwnd uintptr) (Element, error) {
	var out *comObject
	err := a.uia.call(uiaElementFromHandle, hwnd, uintptr(unsafe.Pointer(&out)))
	return a.found(out, err)
}

func (a *automation) FocusedElement() (Element, error) {
	var out *comObject
	err := a.uia.call(uiaGetFocusedElement, uintptr(unsafe.Pointer(&out)))
	return a.found(out, err)
}

// ----- elements -----

type element struct {
	a   *automation
	obj *comObject
}

func (e *element) property(id PropID, cached bool) (any, error) {
	method := elGetCurrentPropertyValueEx
	if cached {
		method = elGetCachedPropertyValueEx
	}
	v := new(variant)
	if err := e.obj.call(method, uintptr(id), 1 /* ignoreDefaultValue */, uintptr(unsafe.Pointer(v))); err != nil {
		return nil, err
	}
	value := v.value(e.a.wrap)
	v.clear()
	return value, nil
}

func (e *element) Prop(id PropID, cached bool) any {
	value, err := e.property(id, cached)
	if err != nil {
		return nil
	}
	return value
}

func (e *element) Current(id PropID) (any, error) { return e.property(id, false) }

func (e *element) Children(cache CacheKind) []Element {
	var kids []Element
	request := e.a.caches[cache]
	var child *comObject
	var err error
	if request != nil {
		err = e.a.walker.call(walkGetFirstChildBuildCache, uintptr(unsafe.Pointer(e.obj)), uintptr(unsafe.Pointer(request)), uintptr(unsafe.Pointer(&child)))
	} else {
		err = e.a.walker.call(walkGetFirstChild, uintptr(unsafe.Pointer(e.obj)), uintptr(unsafe.Pointer(&child)))
	}
	for err == nil && child != nil {
		current := e.a.keep(child)
		kids = append(kids, current)
		if len(kids) > 5000 {
			break
		}
		child = nil
		if request != nil {
			err = e.a.walker.call(walkGetNextSiblingBuildCache, uintptr(unsafe.Pointer(current.obj)), uintptr(unsafe.Pointer(request)), uintptr(unsafe.Pointer(&child)))
		} else {
			err = e.a.walker.call(walkGetNextSibling, uintptr(unsafe.Pointer(current.obj)), uintptr(unsafe.Pointer(&child)))
		}
	}
	return kids
}

// pattern gets a control pattern's interface (release it when done).
func (e *element) pattern(id PatternID) (*comObject, error) {
	iid := patternIIDs[id]
	var out *comObject
	if err := e.obj.call(elGetCurrentPatternAs, uintptr(id), uintptr(unsafe.Pointer(&iid)), uintptr(unsafe.Pointer(&out))); err != nil {
		return nil, err
	}
	if out == nil {
		return nil, &UIAError{HResult: 0x80131509, Message: "The element doesn't support that pattern."}
	}
	return out, nil
}

func (e *element) HasPattern(id PatternID) bool {
	object, err := e.pattern(id)
	if err != nil {
		return false
	}
	object.Release()
	return true
}

// patternCall calls one method of a pattern.
func (e *element) patternCall(id PatternID, method int, args ...uintptr) error {
	object, err := e.pattern(id)
	if err != nil {
		return err
	}
	defer object.Release()
	return object.call(method, args...)
}

// Invoke runs on a thread of its own (in the same multithreaded apartment), so a dialog the app
// opens and waits on doesn't hold up the answer.
func (e *element) Invoke(wait time.Duration) (bool, error) {
	object, err := e.pattern(PatternInvoke)
	if err != nil {
		return true, err
	}
	done := make(chan error, 1)
	go func() {
		// The thread stays locked: it ends with the goroutine, and COM with it.
		runtime.LockOSThread()
		if err := windows.CoInitializeEx(0, windows.COINIT_MULTITHREADED); err != nil && err != syscall.Errno(1) {
			object.Release()
			done <- err
			return
		}
		err := object.call(patternFirstMethod)
		object.Release()
		windows.CoUninitialize()
		done <- err
	}()
	select {
	case err := <-done:
		return true, err
	case <-time.After(wait):
		return false, nil
	}
}

func (e *element) Toggle() error { return e.patternCall(PatternToggle, patternFirstMethod) }
func (e *element) Select() error { return e.patternCall(PatternSelectionItem, patternFirstMethod) }
func (e *element) Expand() error { return e.patternCall(PatternExpandCollapse, patternFirstMethod) }
func (e *element) Collapse() error {
	return e.patternCall(PatternExpandCollapse, expandCollapseCollapse)
}
func (e *element) SetFocus() error { return e.obj.call(elSetFocus) }
func (e *element) Close() error    { return e.patternCall(PatternWindow, patternFirstMethod) }
func (e *element) SetVisualState(state int) error {
	return e.patternCall(PatternWindow, windowSetVisualState, uintptr(state))
}

func (e *element) SetValue(text string) error {
	b := newBSTR(text)
	defer freeBSTR(b)
	return e.patternCall(PatternValue, patternFirstMethod, b)
}

func (e *element) SetRangeValue(value float64) error {
	object, err := e.pattern(PatternRangeValue)
	if err != nil {
		return err
	}
	defer object.Release()
	return callWithDoubles(object, patternFirstMethod, value)
}

func (e *element) Move(x, y float64) error {
	object, err := e.pattern(PatternTransform)
	if err != nil {
		return err
	}
	defer object.Release()
	return callWithDoubles(object, patternFirstMethod, x, y)
}

func (e *element) Resize(width, height float64) error {
	object, err := e.pattern(PatternTransform)
	if err != nil {
		return err
	}
	defer object.Release()
	return callWithDoubles(object, transformResize, width, height)
}

func (e *element) documentRange() (*comObject, error) {
	text, err := e.pattern(PatternText)
	if err != nil {
		return nil, err
	}
	defer text.Release()
	var document *comObject
	if err := text.call(textGetDocumentRange, uintptr(unsafe.Pointer(&document))); err != nil {
		return nil, err
	}
	if document == nil {
		return nil, &UIAError{HResult: 0x80131509, Message: "The element has no text."}
	}
	return document, nil
}

func rangeText(textRange *comObject, max int) (string, error) {
	var b uintptr
	if err := textRange.call(rangeGetText, uintptr(int32(max)), uintptr(unsafe.Pointer(&b))); err != nil {
		return "", err
	}
	return takeBSTR(&b), nil
}

func (e *element) DocumentText(max int) (string, error) {
	document, err := e.documentRange()
	if err != nil {
		return "", err
	}
	defer document.Release()
	return rangeText(document, max)
}

func (e *element) SelectText(location, length, max int) (string, error) {
	document, err := e.documentRange()
	if err != nil {
		return "", err
	}
	defer document.Release()
	var selection *comObject
	if err := document.call(rangeClone, uintptr(unsafe.Pointer(&selection))); err != nil {
		return "", err
	}
	defer selection.Release()
	// An empty range at the start, moved to location, then widened by length.
	if err := selection.call(rangeMoveEndpointByRange, endpointEnd, uintptr(unsafe.Pointer(selection)), endpointStart); err != nil {
		return "", err
	}
	var moved int32
	if location > 0 {
		if err := selection.call(rangeMove, textUnitCharacter, uintptr(int32(location)), uintptr(unsafe.Pointer(&moved))); err != nil {
			return "", err
		}
	}
	if length > 0 {
		if err := selection.call(rangeMoveEndpointByUnit, endpointEnd, textUnitCharacter, uintptr(int32(length)), uintptr(unsafe.Pointer(&moved))); err != nil {
			return "", err
		}
	}
	if err := selection.call(rangeSelect); err != nil {
		return "", err
	}
	return rangeText(selection, max)
}
