//go:build windows

package main

// The System the commands use, on Windows: user32 for windows, focus and input, the process list
// (Toolhelp) for process names, version resources for app names, and UI Automation (uia_windows.go).

import (
	"fmt"
	"runtime"
	"syscall"
	"time"
	"unsafe"

	"golang.org/x/sys/windows"
)

var (
	user32                            = windows.NewLazySystemDLL("user32.dll")
	procSendInput                     = user32.NewProc("SendInput")
	procGetSystemMetrics              = user32.NewProc("GetSystemMetrics")
	procSetForegroundWindow           = user32.NewProc("SetForegroundWindow")
	procBringWindowToTop              = user32.NewProc("BringWindowToTop")
	procAttachThreadInput             = user32.NewProc("AttachThreadInput")
	procMapVirtualKeyW                = user32.NewProc("MapVirtualKeyW")
	procSetProcessDpiAwarenessContext = user32.NewProc("SetProcessDpiAwarenessContext")
	procSetProcessDPIAware            = user32.NewProc("SetProcessDPIAware")
	procGetWindow                     = user32.NewProc("GetWindow")
	procGetWindowLongW                = user32.NewProc("GetWindowLongW")
	procPostMessageW                  = user32.NewProc("PostMessageW")
)

type winSystem struct {
	*automation
	processes map[int]string // this request's process list: pid -> name without .exe
}

func openSystem() (System, error) {
	if err := windows.CoInitializeEx(0, windows.COINIT_MULTITHREADED); err != nil && err != syscall.Errno(1) /* S_FALSE */ {
		return nil, err
	}
	dpiAware()
	a, err := newAutomation()
	if err != nil {
		return nil, err
	}
	return &winSystem{automation: a}, nil
}

// dpiAware: physical pixels everywhere, so UI Automation frames and SendInput points are in the
// same space (per-monitor v2, or system DPI aware on Windows before 10 1703).
func dpiAware() {
	if procSetProcessDpiAwarenessContext.Find() == nil {
		const perMonitorAwareV2 = ^uintptr(3) // DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 (-4)
		if r, _, _ := procSetProcessDpiAwarenessContext.Call(perMonitorAwareV2); r != 0 {
			return
		}
	}
	if procSetProcessDPIAware.Find() == nil {
		_, _, _ = procSetProcessDPIAware.Call()
	}
}

func (s *winSystem) BeginRequest() { s.processes = nil }

func (s *winSystem) EndRequest() {
	s.automation.releaseAll()
	s.processes = nil
}

func (s *winSystem) ForegroundWindow() uintptr { return uintptr(windows.GetForegroundWindow()) }

func (s *winSystem) WindowProcessID(hwnd uintptr) int {
	var pid uint32
	_, _ = windows.GetWindowThreadProcessId(windows.HWND(hwnd), &pid)
	return int(pid)
}

func (s *winSystem) ForceForeground(hwnd uintptr) {
	if r, _, _ := procSetForegroundWindow.Call(hwnd); r != 0 {
		return
	}
	foreground := windows.GetForegroundWindow()
	var foregroundThread uint32
	if foreground != 0 {
		var ignored uint32
		foregroundThread, _ = windows.GetWindowThreadProcessId(foreground, &ignored)
	}
	thread := windows.GetCurrentThreadId()
	if foregroundThread != 0 && foregroundThread != thread {
		if r, _, _ := procAttachThreadInput.Call(uintptr(thread), uintptr(foregroundThread), 1); r != 0 {
			_, _, _ = procSetForegroundWindow.Call(hwnd)
			_, _, _ = procBringWindowToTop.Call(hwnd)
			_, _, _ = procAttachThreadInput.Call(uintptr(thread), uintptr(foregroundThread), 0)
		}
	}
}

// processList is the processes running now (once per request), like .NET's process list.
func (s *winSystem) processList() map[int]string {
	if s.processes != nil {
		return s.processes
	}
	s.processes = map[int]string{}
	snapshot, err := windows.CreateToolhelp32Snapshot(windows.TH32CS_SNAPPROCESS, 0)
	if err != nil {
		return s.processes
	}
	defer windows.CloseHandle(snapshot)
	var entry windows.ProcessEntry32
	entry.Size = uint32(unsafe.Sizeof(entry))
	for err := windows.Process32First(snapshot, &entry); err == nil; err = windows.Process32Next(snapshot, &entry) {
		s.processes[int(entry.ProcessID)] = shortProcessName(windows.UTF16ToString(entry.ExeFile[:]))
	}
	return s.processes
}

func (s *winSystem) ProcessExists(pid int) bool {
	_, ok := s.processList()[pid]
	return ok
}

func (s *winSystem) ProcessName(pid int) (string, bool) {
	name, ok := s.processList()[pid]
	return name, ok
}

// FileDescription reads the app's file description the way .NET's MainModule.FileVersionInfo does:
// it needs to read the process's memory, which an app running as administrator doesn't allow.
func (s *winSystem) FileDescription(pid int) (string, bool) {
	process, err := windows.OpenProcess(windows.PROCESS_QUERY_INFORMATION|windows.PROCESS_VM_READ, false, uint32(pid))
	if err != nil {
		return "", false
	}
	defer windows.CloseHandle(process)
	buffer := make([]uint16, 32768)
	size := uint32(len(buffer))
	if err := windows.QueryFullProcessImageName(process, 0, &buffer[0], &size); err != nil {
		return "", false
	}
	return fileDescription(windows.UTF16ToString(buffer[:size]))
}

func fileDescription(path string) (string, bool) {
	size, err := windows.GetFileVersionInfoSize(path, nil)
	if err != nil || size == 0 {
		return "", false
	}
	data := make([]byte, size)
	if err := windows.GetFileVersionInfo(path, 0, size, unsafe.Pointer(&data[0])); err != nil {
		return "", false
	}
	// The file's own language first, then US English in the usual code pages (as .NET tries them).
	var codes []string
	var translation unsafe.Pointer
	var length uint32
	if windows.VerQueryValue(unsafe.Pointer(&data[0]), `\VarFileInfo\Translation`, unsafe.Pointer(&translation), &length) == nil && length >= 4 && translation != nil {
		language := *(*uint16)(translation)
		codePage := *(*uint16)(unsafe.Add(translation, 2))
		codes = append(codes, fmt.Sprintf("%04x%04x", language, codePage))
	}
	codes = append(codes, "040904b0", "040904e4", "04090000")
	for _, code := range codes {
		var value unsafe.Pointer
		var chars uint32
		if windows.VerQueryValue(unsafe.Pointer(&data[0]), `\StringFileInfo\`+code+`\FileDescription`, unsafe.Pointer(&value), &chars) == nil && value != nil && chars > 0 {
			text := windows.UTF16PtrToString((*uint16)(value))
			runtime.KeepAlive(data)
			return text, true
		}
	}
	runtime.KeepAlive(data)
	return "", false
}

// The main window search for CloseMainWindow: EnumWindows' callback runs on the calling thread,
// which is always the request thread, so plain variables are enough.
var (
	mainWindowPid   uint32
	mainWindowFound uintptr
	mainWindowEnum  = windows.NewCallback(func(hwnd uintptr, _ uintptr) uintptr {
		var pid uint32
		_, _ = windows.GetWindowThreadProcessId(windows.HWND(hwnd), &pid)
		owner, _, _ := procGetWindow.Call(hwnd, 4 /* GW_OWNER */)
		if pid == mainWindowPid && owner == 0 && windows.IsWindowVisible(windows.HWND(hwnd)) {
			mainWindowFound = hwnd
			return 0
		}
		return 1
	})
)

// CloseMainWindow is .NET's Process.CloseMainWindow: WM_CLOSE to the first visible window without
// an owner, unless it's disabled (a modal dialog is up). Like clicking X: never a kill.
func (s *winSystem) CloseMainWindow(pid int) bool {
	mainWindowPid, mainWindowFound = uint32(pid), 0
	_ = windows.EnumWindows(mainWindowEnum, nil)
	window := mainWindowFound
	if window == 0 {
		return false
	}
	const gwlStyle = ^uintptr(15) // GWL_STYLE (-16)
	style, _, _ := procGetWindowLongW.Call(window, gwlStyle)
	if uint32(style)&0x08000000 /* WS_DISABLED */ != 0 {
		return false
	}
	_, _, _ = procPostMessageW.Call(window, 0x0010 /* WM_CLOSE */, 0, 0)
	return true
}

func systemMetric(index uintptr) int {
	r, _, _ := procGetSystemMetrics.Call(index)
	return int(int32(r))
}

func (s *winSystem) VirtualScreen() Screen {
	return Screen{Left: systemMetric(76), Top: systemMetric(77), Width: systemMetric(78), Height: systemMetric(79)}
}

// The INPUT structure on 64-bit Windows: a type, then a union whose largest member is MOUSEINPUT.
type mouseInputRaw struct {
	dx, dy    int32
	mouseData uint32
	flags     uint32
	time      uint32
	extraInfo uintptr
}

type keyboardInputRaw struct {
	vk, scan  uint16
	flags     uint32
	time      uint32
	extraInfo uintptr
}

type inputRaw struct {
	kind uint32
	_    uint32
	mi   mouseInputRaw
}

func (s *winSystem) SendInput(events []InputEvent) (int, uint32) {
	inputs := make([]inputRaw, len(events))
	for index, event := range events {
		if event.Mouse {
			inputs[index].kind = 0 // INPUT_MOUSE
			inputs[index].mi = mouseInputRaw{dx: event.Dx, dy: event.Dy, mouseData: event.Data, flags: event.Flags}
		} else {
			inputs[index].kind = 1 // INPUT_KEYBOARD
			*(*keyboardInputRaw)(unsafe.Pointer(&inputs[index].mi)) = keyboardInputRaw{vk: event.Vk, scan: event.Scan, flags: event.Flags}
		}
	}
	sent, _, lastError := procSendInput.Call(uintptr(len(inputs)), uintptr(unsafe.Pointer(&inputs[0])), unsafe.Sizeof(inputs[0]))
	var code uint32
	if errno, ok := lastError.(syscall.Errno); ok {
		code = uint32(errno)
	}
	return int(uint32(sent)), code
}

func (s *winSystem) MapVirtualKey(vk uint16) uint16 {
	r, _, _ := procMapVirtualKeyW.Call(uintptr(vk), 0 /* MAPVK_VK_TO_VSC */)
	return uint16(r)
}

func (s *winSystem) DoubleArguments() bool { return doubleArguments }

func (s *winSystem) Sleep(d time.Duration) { time.Sleep(d) }

func (s *winSystem) Now() time.Time { return time.Now() }
