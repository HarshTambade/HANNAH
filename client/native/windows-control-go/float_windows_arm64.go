//go:build windows && arm64

package main

// On Arm64, doubles go in the floating-point registers, which Go's Windows system calls don't set:
// a COM method taking a double can't be called from here. The commands that need one (increment,
// decrement, moving and resizing a window) answer HELPER_FALLBACK before doing anything, and the
// app runs them through the PowerShell helper.
const doubleArguments = false

func callWithDoubles(object *comObject, method int, values ...float64) error {
	return errNeedsFallback
}
