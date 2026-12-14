package main

// The wire format, shared with the PowerShell helper (client/native/windows-control/hannah_uia_control.ps1)
// and the macOS and Linux helpers: JSON options in, one JSON object out, {"ok": true, ...} or
// {"ok": false, "code": "...", "error": "..."}. Answers are ASCII: everything outside printable
// ASCII is a \u escape (UTF-16 code units), so they survive any console code page.

import (
	"bytes"
	"encoding/json"
	"fmt"
	"math"
	"strconv"
	"strings"
	"unicode/utf16"
)

// HelperError is a refusal or failure the helper answers with a code, like the PowerShell
// helper's HannahHelperError.
type HelperError struct {
	Code    string
	Message string
}

func (e *HelperError) Error() string { return e.Message }

func fail(code, message string) error { return &HelperError{Code: code, Message: message} }

// UIAError is a failed UI Automation (COM) call, by HRESULT.
type UIAError struct {
	HResult uint32
	Message string
}

func (e *UIAError) Error() string { return e.Message }

// HRESULTs .NET's UI Automation client turns into ElementNotAvailableException: the element (or the
// app behind it) went away. The RPC ones are the app's process ending mid-call.
var notAvailableHResults = map[uint32]bool{
	0x80040201: true, // UIA_E_ELEMENTNOTAVAILABLE
	0x80010108: true, // RPC_E_DISCONNECTED
	0x800706BA: true, // RPC_S_SERVER_UNAVAILABLE
	0x800401FD: true, // CO_E_OBJNOTCONNECTED
}

// HRESULTs .NET turns into InvalidOperationException (ElementNotEnabledException is one).
var invalidOperationHResults = map[uint32]bool{
	0x80131509: true, // UIA_E_INVALIDOPERATION (COR_E_INVALIDOPERATION)
	0x80040200: true, // UIA_E_ELEMENTNOTENABLED
}

func isNotAvailable(err error) bool {
	e, ok := err.(*UIAError)
	return ok && notAvailableHResults[e.HResult]
}

func isInvalidOperation(err error) bool {
	e, ok := err.(*UIAError)
	return ok && invalidOperationHResults[e.HResult]
}

// errNeedsFallback: the helper can't do this request on this build (Windows on Arm can't pass a
// double to a COM method from Go). Nothing was done; the app runs the request through PowerShell.
var errNeedsFallback = fail("HELPER_FALLBACK", "This request needs HANNAH's PowerShell helper on this computer.")

// ----- ordered JSON objects -----

// Obj is a JSON object that keeps its keys in insertion order, as the C# Dictionary the PowerShell
// helper writes does. Setting an existing key replaces its value in place.
type Obj struct {
	keys []string
	vals map[string]any
}

func NewObj() *Obj { return &Obj{vals: map[string]any{}} }

func (o *Obj) Set(key string, value any) *Obj {
	if _, ok := o.vals[key]; !ok {
		o.keys = append(o.keys, key)
	}
	o.vals[key] = value
	return o
}

func (o *Obj) Get(key string) (any, bool) {
	v, ok := o.vals[key]
	return v, ok
}

func (o *Obj) Has(key string) bool { _, ok := o.vals[key]; return ok }

func (o *Obj) Keys() []string { return append([]string(nil), o.keys...) }

// OK reports whether this is a successful answer ({"ok": true, ...}).
func (o *Obj) OK() bool { v, _ := o.vals["ok"].(bool); return v }

func failure(code, message string) *Obj {
	return NewObj().Set("ok", false).Set("code", code).Set("error", message)
}

// ----- writing JSON -----

// encodeJSON writes a value as the PowerShell helper's WriteJson does: compact, ASCII only.
func encodeJSON(v any) string {
	var b strings.Builder
	writeJSON(&b, v)
	return b.String()
}

func writeJSON(b *strings.Builder, value any) {
	switch v := value.(type) {
	case nil:
		b.WriteString("null")
	case string:
		writeString(b, v)
	case bool:
		if v {
			b.WriteString("true")
		} else {
			b.WriteString("false")
		}
	case int:
		b.WriteString(strconv.Itoa(v))
	case int32:
		b.WriteString(strconv.FormatInt(int64(v), 10))
	case int64:
		b.WriteString(strconv.FormatInt(v, 10))
	case uint32:
		b.WriteString(strconv.FormatUint(uint64(v), 10))
	case float64:
		if math.IsNaN(v) || math.IsInf(v, 0) {
			b.WriteString("null")
		} else {
			b.WriteString(formatRoundTrip(v))
		}
	case json.Number:
		b.WriteString(string(v))
	case *Obj:
		if v == nil {
			b.WriteString("null")
			return
		}
		b.WriteByte('{')
		for i, key := range v.keys {
			if i > 0 {
				b.WriteByte(',')
			}
			writeString(b, key)
			b.WriteByte(':')
			writeJSON(b, v.vals[key])
		}
		b.WriteByte('}')
	case []any:
		b.WriteByte('[')
		for i, item := range v {
			if i > 0 {
				b.WriteByte(',')
			}
			writeJSON(b, item)
		}
		b.WriteByte(']')
	case []string:
		b.WriteByte('[')
		for i, item := range v {
			if i > 0 {
				b.WriteByte(',')
			}
			writeString(b, item)
		}
		b.WriteByte(']')
	case []*Obj:
		b.WriteByte('[')
		for i, item := range v {
			if i > 0 {
				b.WriteByte(',')
			}
			writeJSON(b, item)
		}
		b.WriteByte(']')
	case map[string]any:
		// Only echoes of the input reach here; keys in a stable order.
		o := NewObj()
		for _, key := range sortedKeys(v) {
			o.Set(key, v[key])
		}
		writeJSON(b, o)
	default:
		writeString(b, fmt.Sprint(v))
	}
}

func writeString(b *strings.Builder, s string) {
	b.WriteByte('"')
	for _, c := range utf16.Encode([]rune(s)) {
		switch c {
		case '"':
			b.WriteString(`\"`)
		case '\\':
			b.WriteString(`\\`)
		case '\n':
			b.WriteString(`\n`)
		case '\r':
			b.WriteString(`\r`)
		case '\t':
			b.WriteString(`\t`)
		default:
			if c < 0x20 || c > 0x7e {
				fmt.Fprintf(b, `\u%04x`, c)
			} else {
				b.WriteByte(byte(c))
			}
		}
	}
	b.WriteByte('"')
}

// formatRoundTrip is .NET's double.ToString("R"): the shortest text that reads back as the same
// number, in scientific notation (1E-07, 1E+15) outside 1e-5 to 1e15.
func formatRoundTrip(v float64) string {
	if v == 0 {
		return "0"
	}
	scientific := strconv.FormatFloat(v, 'e', -1, 64)
	exp, _ := strconv.Atoi(scientific[strings.IndexByte(scientific, 'e')+1:])
	if exp < -5 || exp >= 15 {
		return strings.ToUpper(strconv.FormatFloat(v, 'e', -1, 64))
	}
	return strconv.FormatFloat(v, 'f', -1, 64)
}

// formatGeneral is .NET's double.ToString("G"): at most 15 significant digits.
func formatGeneral(v float64) string {
	return strings.ToUpper(strconv.FormatFloat(v, 'g', 15, 64))
}

// ----- reading the options -----

// Options are the request's JSON options, read the way the PowerShell helper reads them.
type Options map[string]any

func parseOptions(raw []byte) (Options, error) {
	if len(bytes.TrimSpace(raw)) == 0 {
		return Options{}, nil
	}
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.UseNumber()
	var parsed any
	if err := decoder.Decode(&parsed); err != nil {
		return nil, fail("BAD_INPUT", "The options aren't a JSON object.")
	}
	// Anything after the object is as bad as no object.
	if _, err := decoder.Token(); err == nil {
		return nil, fail("BAD_INPUT", "The options aren't a JSON object.")
	}
	object, ok := parsed.(map[string]any)
	if !ok {
		return nil, fail("BAD_INPUT", "The options aren't a JSON object.")
	}
	return Options(object), nil
}

// Number is a numeric option; strings, booleans, objects and arrays aren't numbers.
func (o Options) Number(key string) (float64, bool) {
	n, ok := o[key].(json.Number)
	if !ok {
		return 0, false
	}
	value, err := strconv.ParseFloat(string(n), 64)
	if err != nil || math.IsInf(value, 0) {
		return 0, false
	}
	return value, true
}

// Text is a string option (absent when it isn't a string).
func (o Options) Text(key string) (string, bool) {
	s, ok := o[key].(string)
	return s, ok
}

// Integer is a numeric option cast to int as C# does ((int)value: truncated).
func (o Options) Integer(key string, fallback int) int {
	value, ok := o.Number(key)
	if !ok {
		return fallback
	}
	return csInt(value)
}

// csInt is C#'s unchecked (int) cast of a double: truncation, and int.MinValue when out of range.
func csInt(v float64) int {
	t := math.Trunc(v)
	if math.IsNaN(t) || t < math.MinInt32 || t > math.MaxInt32 {
		return math.MinInt32
	}
	return int(t)
}

func clampInt(v, lo, hi int) int { return max(lo, min(v, hi)) }
