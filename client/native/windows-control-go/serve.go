package main

// `serve`: the helper stays running and answers one JSON request per line.
//
//	in:  {"id": 7, "command": "observe", "args": {"pid": 4242, "maxNodes": 300}}
//	out: {"id": 7, "ok": true, "app": {...}, ...}
//
// Answers carry the request's id (any JSON string or number), in the order requests came. A
// request that runs past its time (its timeoutMs, 1-16 s, plus requestGrace) is answered with
// TIMEOUT and the helper exits: a UI Automation call stuck in another app can't be cancelled, and
// the app starts a fresh helper for the next request. End of input (the app closed the pipe, or
// quit) stops the helper.

import (
	"bufio"
	"bytes"
	"encoding/json"
	"io"
	"os"
	"sync"
	"time"
)

const requestGrace = 3 * time.Second

type server struct {
	in    io.Reader
	out   io.Writer
	do    func(command string, raw []byte) *Obj
	exit  func(code int)
	grace time.Duration
	mu    sync.Mutex
}

func newServer(in io.Reader, out io.Writer, do func(string, []byte) *Obj) *server {
	return &server{in: in, out: out, do: do, exit: os.Exit, grace: requestGrace}
}

func (s *server) run() int {
	reader := bufio.NewReaderSize(s.in, 64*1024)
	for {
		line, err := reader.ReadBytes('\n')
		if len(bytes.TrimSpace(line)) > 0 {
			s.handle(line)
		}
		if err != nil {
			return 0
		}
	}
}

func (s *server) write(id any, answer *Obj) {
	reply := NewObj().Set("id", id)
	for _, key := range answer.keys {
		reply.Set(key, answer.vals[key])
	}
	text := encodeJSON(reply) + "\n"
	s.mu.Lock()
	defer s.mu.Unlock()
	_, _ = io.WriteString(s.out, text)
}

// requestLimit is how long a request may run before the helper gives up on it.
func requestLimit(args []byte, grace time.Duration) time.Duration {
	timeoutMs := 15000
	if options, err := parseOptions(args); err == nil {
		timeoutMs = options.Integer("timeoutMs", 15000)
	}
	return time.Duration(clampInt(timeoutMs, 1000, 16000))*time.Millisecond + grace
}

func decodeValue(raw json.RawMessage) (any, error) {
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.UseNumber()
	var value any
	err := decoder.Decode(&value)
	return value, err
}

func (s *server) handle(line []byte) {
	var envelope map[string]json.RawMessage
	if err := json.Unmarshal(line, &envelope); err != nil || envelope == nil {
		s.write(nil, failure("BAD_INPUT", `Each request is one JSON object per line: {"id": ..., "command": ..., "args": {...}}.`))
		return
	}
	var id any
	if raw, ok := envelope["id"]; ok {
		value, err := decodeValue(raw)
		switch value.(type) {
		case string, json.Number, nil:
			if err == nil {
				id = value
			}
		}
	}
	var command string
	if raw, ok := envelope["command"]; !ok || json.Unmarshal(raw, &command) != nil || command == "" {
		s.write(id, failure("USAGE", "Each request needs a command."))
		return
	}
	var args []byte
	if raw, ok := envelope["args"]; ok && string(bytes.TrimSpace(raw)) != "null" {
		args = raw
	}
	timedOut := make(chan struct{})
	timer := time.AfterFunc(requestLimit(args, s.grace), func() {
		s.write(id, failure("TIMEOUT", "The app didn't answer in time."))
		close(timedOut)
		s.exit(2)
	})
	answer := s.do(command, args)
	if !timer.Stop() {
		// Answered as a timeout already (and the helper is exiting).
		<-timedOut
		return
	}
	s.write(id, answer)
}
