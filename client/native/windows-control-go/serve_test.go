package main

import (
	"bytes"
	"encoding/json"
	"strings"
	"testing"
	"time"
)

func serveLines(t *testing.T, input string, do func(string, []byte) *Obj) []map[string]any {
	t.Helper()
	var out bytes.Buffer
	server := newServer(strings.NewReader(input), &out, do)
	server.exit = func(code int) { t.Fatalf("the helper exited (%d)", code) }
	if code := server.run(); code != 0 {
		t.Fatalf("serve returned %d", code)
	}
	var answers []map[string]any
	for _, line := range strings.Split(strings.TrimSuffix(out.String(), "\n"), "\n") {
		if line == "" {
			continue
		}
		for _, c := range line {
			if c < 0x20 || c > 0x7e {
				t.Fatalf("not ASCII: %q", line)
			}
		}
		var answer map[string]any
		decoder := json.NewDecoder(strings.NewReader(line))
		decoder.UseNumber()
		if err := decoder.Decode(&answer); err != nil {
			t.Fatalf("not JSON: %q", line)
		}
		answers = append(answers, answer)
	}
	return answers
}

func TestServeAnswersEachRequestWithItsID(t *testing.T) {
	s, _ := newDesktop()
	w := startWorker(func() (System, error) { return s, nil })
	input := strings.Join([]string{
		`{"id": 1, "command": "status"}`,
		``,
		`{"id": "b", "command": "running", "args": {}}`,
		`{"id": 3, "command": "key", "args": {"key": "s", "modifiers": ["cmd"]}}`,
		`not json`,
		`{"id": 5}`,
		`{"id": 6, "command": "observe", "args": null}`,
		`{"id": 7, "command": "type", "args": "text"}`,
		`{"id": 8, "command": "type", "args": {"text": "café"}}`,
	}, "\n") // no newline after the last request: it's still answered
	answers := serveLines(t, input, w.do)
	if len(answers) != 8 {
		t.Fatalf("%d answers: %v", len(answers), answers)
	}
	if answers[0]["id"] != json.Number("1") || answers[0]["ok"] != true || answers[0]["helper"] != "go" {
		t.Fatalf("status %v", answers[0])
	}
	if answers[1]["id"] != "b" || answers[1]["apps"] == nil {
		t.Fatalf("running %v", answers[1])
	}
	if answers[2]["id"] != json.Number("3") || answers[2]["code"] != "BAD_INPUT" {
		t.Fatalf("cmd key %v", answers[2])
	}
	if answers[3]["id"] != nil || answers[3]["code"] != "BAD_INPUT" {
		t.Fatalf("bad line %v", answers[3])
	}
	if answers[4]["id"] != json.Number("5") || answers[4]["code"] != "USAGE" {
		t.Fatalf("no command %v", answers[4])
	}
	if answers[5]["id"] != json.Number("6") || answers[5]["ok"] != true || answers[5]["elements"] == nil {
		t.Fatalf("observe %v", answers[5])
	}
	if answers[6]["code"] != "BAD_INPUT" || answers[6]["error"] != "The options aren't a JSON object." {
		t.Fatalf("args not an object %v", answers[6])
	}
	if answers[7]["typed"] != json.Number("4") {
		t.Fatalf("type %v", answers[7])
	}
	// The answer keys start with the id, then the PowerShell helper's.
	var out bytes.Buffer
	newServer(strings.NewReader(`{"id":9,"command":"request-access"}`), &out, w.do).run()
	if out.String() != "{\"id\":9,\"ok\":true,\"accessibility\":true}\n" {
		t.Fatalf("%q", out.String())
	}
	if s.requests != 7 { // the bad line and the one without a command never reach it
		t.Fatalf("every request reached the desktop (%d)", s.requests)
	}
}

func TestServeGivesUpOnAStuckRequestAndExits(t *testing.T) {
	var out bytes.Buffer
	release := make(chan struct{})
	exited := make(chan int, 1)
	server := newServer(strings.NewReader(`{"id": 42, "command": "observe", "args": {"timeoutMs": 1000}}`+"\n"), &out, func(string, []byte) *Obj {
		<-release
		return NewObj().Set("ok", true)
	})
	server.grace = -900 * time.Millisecond // 1 s timeout - 0.9 s: gives up after 100 ms
	server.exit = func(code int) { exited <- code }
	done := make(chan struct{})
	go func() { server.run(); close(done) }()
	select {
	case code := <-exited:
		if code != 2 {
			t.Fatalf("exit %d", code)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("the stuck request wasn't given up")
	}
	close(release)
	<-done
	if out.String() != `{"id":42,"ok":false,"code":"TIMEOUT","error":"The app didn't answer in time."}`+"\n" {
		t.Fatalf("%q", out.String())
	}
}

func TestRequestLimit(t *testing.T) {
	if got := requestLimit(nil, requestGrace); got != 18*time.Second {
		t.Fatal(got)
	}
	if got := requestLimit([]byte(`{"timeoutMs": 999999}`), requestGrace); got != 19*time.Second {
		t.Fatal(got)
	}
	if got := requestLimit([]byte(`{"timeoutMs": 10}`), 0); got != time.Second {
		t.Fatal(got)
	}
}
