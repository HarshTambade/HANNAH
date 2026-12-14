//go:build windows

package main

// Just enough COM to call UI Automation: vtable calls, HRESULTs, BSTRs and VARIANTs. No cgo and no
// COM library: the interfaces' method orders come from the Windows SDK's UIAutomationClient.h.

import (
	"fmt"
	"math"
	"syscall"
	"unicode/utf16"
	"unsafe"

	"golang.org/x/sys/windows"
)

var (
	ole32                   = windows.NewLazySystemDLL("ole32.dll")
	oleaut32                = windows.NewLazySystemDLL("oleaut32.dll")
	procCoCreateInstance    = ole32.NewProc("CoCreateInstance")
	procSysAllocStringLen   = oleaut32.NewProc("SysAllocStringLen")
	procSysFreeString       = oleaut32.NewProc("SysFreeString")
	procSysStringLen        = oleaut32.NewProc("SysStringLen")
	procVariantClear        = oleaut32.NewProc("VariantClear")
	iidIUnknown             = windows.GUID{Data1: 0x00000000, Data2: 0x0000, Data3: 0x0000, Data4: [8]byte{0xc0, 0, 0, 0, 0, 0, 0, 0x46}}
	iidIUIAutomationElement = windows.GUID{Data1: 0xd22108aa, Data2: 0x8ac5, Data3: 0x49a5, Data4: [8]byte{0x83, 0x7b, 0x37, 0xbb, 0xb3, 0xd7, 0x59, 0x1e}}
)

// comObject is a COM interface pointer: its first field is the vtable.
type comObject struct{ vtbl *[128]uintptr }

// call calls a method by its vtable index. The pointer arguments (out-parameters) are kept on the
// heap and alive for the call.
//
//go:uintptrescapes
func (o *comObject) call(method int, args ...uintptr) error {
	all := make([]uintptr, 0, len(args)+1)
	all = append(all, uintptr(unsafe.Pointer(o)))
	all = append(all, args...)
	r, _, _ := syscall.SyscallN(o.vtbl[method], all...)
	return hresultError(uint32(r))
}

func (o *comObject) Release() {
	if o != nil {
		_ = o.call(2)
	}
}

func (o *comObject) AddRef() { _ = o.call(1) }

func (o *comObject) queryInterface(iid *windows.GUID) (*comObject, error) {
	var out *comObject
	if err := o.call(0, uintptr(unsafe.Pointer(iid)), uintptr(unsafe.Pointer(&out))); err != nil {
		return nil, err
	}
	return out, nil
}

// Messages for the HRESULTs UI Automation returns most, worded as .NET's exceptions are.
var hresultMessages = map[uint32]string{
	0x80040200: "The element is not enabled.",
	0x80040201: "The element is not available.",
	0x80040202: "The element has no clickable point.",
	0x80040204: "The operation is not supported.",
	0x80131505: "The operation timed out.",
	0x80131509: "Operation is not valid due to the current state of the object.",
	0x80004001: "The method or operation is not implemented.",
	0x80004005: "Unspecified error.",
	0x80070057: "The parameter is incorrect.",
	0x80010108: "The object invoked has disconnected from its clients.",
	0x800706BA: "The RPC server is unavailable.",
}

func hresultError(hr uint32) error {
	if int32(hr) >= 0 {
		return nil
	}
	message, ok := hresultMessages[hr]
	if !ok {
		if hr&0xFFFF0000 == 0x80070000 {
			message = syscall.Errno(hr & 0xFFFF).Error()
		} else {
			message = fmt.Sprintf("HRESULT 0x%08X", hr)
		}
	}
	return &UIAError{HResult: hr, Message: message}
}

// pointerIn reads a pointer stored in a uintptr-typed field (a VARIANT's or SAFEARRAY's), without
// a uintptr-to-pointer conversion.
func pointerIn(field *uintptr) unsafe.Pointer { return *(*unsafe.Pointer)(unsafe.Pointer(field)) }

// ----- BSTR -----

// newBSTR allocates a BSTR (embedded NULs kept); free it with freeBSTR.
func newBSTR(text string) uintptr {
	units := utf16.Encode([]rune(text))
	var first *uint16
	if len(units) > 0 {
		first = &units[0]
	}
	r, _, _ := procSysAllocStringLen.Call(uintptr(unsafe.Pointer(first)), uintptr(len(units)))
	return r
}

func freeBSTR(b uintptr) {
	if b != 0 {
		_, _, _ = procSysFreeString.Call(b)
	}
}

// bstrText reads (and doesn't free) the BSTR stored in field.
func bstrText(field *uintptr) string {
	if *field == 0 {
		return ""
	}
	n, _, _ := procSysStringLen.Call(*field)
	if n == 0 {
		return ""
	}
	return string(utf16.Decode(unsafe.Slice((*uint16)(pointerIn(field)), int(n))))
}

// takeBSTR reads a BSTR out-parameter and frees it.
func takeBSTR(field *uintptr) string {
	text := bstrText(field)
	freeBSTR(*field)
	*field = 0
	return text
}

// ----- VARIANT -----

const (
	vtEmpty   = 0
	vtI2      = 2
	vtI4      = 3
	vtR4      = 4
	vtR8      = 5
	vtBSTR    = 8
	vtBool    = 11
	vtUnknown = 13
	vtUI4     = 19
	vtInt     = 22
	vtArray   = 0x2000
)

// variant is a VARIANT (24 bytes on 64-bit Windows): the type, then the value union.
type variant struct {
	vt  uint16
	_   [3]uint16
	val uintptr
	_   uintptr
}

func (v *variant) clear() { _, _, _ = procVariantClear.Call(uintptr(unsafe.Pointer(v))) }

// safeArray is a one-dimensional SAFEARRAY's header.
type safeArray struct {
	dims        uint16
	features    uint16
	elementSize uint32
	locks       uint32
	data        uintptr
	elements    uint32
	lowerBound  int32
}

// value turns a VARIANT into a Go value: string, bool, int, float64, Rect (a bounding rectangle) or
// an element (wrap); nil for anything else, including UI Automation's "not supported" value.
func (v *variant) value(wrap func(*comObject) any) any {
	switch v.vt {
	case vtBSTR:
		return bstrText(&v.val)
	case vtBool:
		return int16(v.val) != 0
	case vtI4, vtInt:
		return int(int32(v.val))
	case vtI2:
		return int(int16(v.val))
	case vtUI4:
		return int(uint32(v.val))
	case vtR8:
		return math.Float64frombits(uint64(v.val))
	case vtR4:
		return float64(math.Float32frombits(uint32(v.val)))
	case vtUnknown:
		unknown := (*comObject)(pointerIn(&v.val))
		if unknown == nil || wrap == nil {
			return nil
		}
		return wrap(unknown)
	case vtArray | vtR8:
		array := (*safeArray)(pointerIn(&v.val))
		if array == nil || array.dims != 1 || array.elements < 4 || array.elementSize != 8 {
			return nil
		}
		values := unsafe.Slice((*float64)(pointerIn(&array.data)), int(array.elements))
		return Rect{X: values[0], Y: values[1], Width: values[2], Height: values[3]}
	}
	return nil
}
