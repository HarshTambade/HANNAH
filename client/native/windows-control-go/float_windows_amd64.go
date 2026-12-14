//go:build windows && amd64

package main

import "math"

// On x64, Go's Windows system calls load the first four arguments into the XMM registers as well
// as the integer ones, so a COM method taking doubles (this, x, y) gets them where the x64 calling
// convention expects them.
const doubleArguments = true

func callWithDoubles(object *comObject, method int, values ...float64) error {
	args := make([]uintptr, len(values))
	for index, value := range values {
		args[index] = uintptr(math.Float64bits(value))
	}
	return object.call(method, args...)
}
