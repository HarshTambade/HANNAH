// hannah-control.exe: HANNAH's Windows desktop-control helper (UI Automation and SendInput), a
// native replacement for client/native/windows-control/hannah_uia_control.ps1 that answers in
// milliseconds instead of starting Windows PowerShell for every request.
//
// Two ways to run it:
//
//	hannah-control.exe <command> [json options]   one request (options on stdin when not given),
//	                                              one JSON answer on stdout; exit 0 when ok, 1 when not
//	hannah-control.exe serve                      one JSON request per line on stdin
//	                                              ({"id", "command", "args"}), one JSON answer per line
//	                                              on stdout ({"id", "ok", ...}); stops at end of input
//
// The commands, answers, checks and refusal messages are the PowerShell helper's (commands.go). The
// app (plugins/desktop-tools/electron/dist/control.mjs) starts `serve` on first use, keeps it
// running while HANNAH is controlling the computer, and falls back to the PowerShell helper when
// this one is missing or can't start.
package main

import (
	"errors"
	"fmt"
	"io"
	"os"
	"runtime"
)

var errWindowsOnly = errors.New("hannah-control runs on Windows only.")

func main() {
	os.Exit(cli(os.Args[1:], os.Stdin, os.Stdout, openSystem))
}

func cli(args []string, stdin io.Reader, stdout io.Writer, open func() (System, error)) int {
	if len(args) == 0 {
		fmt.Fprintln(stdout, encodeJSON((&Engine{}).Handle("", nil)))
		return 1
	}
	w := startWorker(open)
	if args[0] == "serve" {
		return newServer(stdin, stdout, w.do).run()
	}
	var raw []byte
	if len(args) > 1 {
		raw = []byte(args[1])
	} else {
		read, err := io.ReadAll(stdin)
		if err != nil {
			read = nil
		}
		raw = read
	}
	answer := w.do(args[0], raw)
	fmt.Fprintln(stdout, encodeJSON(answer))
	if answer.OK() {
		return 0
	}
	return 1
}

// worker runs every request on one OS thread: COM is initialized there (multithreaded apartment),
// and the IUIAutomation object and the per-request state live there. Requests run one at a time,
// in the order they came; input from two requests never interleaves.
type worker struct{ jobs chan job }

type job struct {
	command string
	raw     []byte
	answer  chan *Obj
}

func startWorker(open func() (System, error)) *worker {
	w := &worker{jobs: make(chan job)}
	go func() {
		runtime.LockOSThread()
		sys, err := open()
		engine := &Engine{sys: sys, loadErr: err}
		for j := range w.jobs {
			j.answer <- engine.Handle(j.command, j.raw)
		}
	}()
	return w
}

func (w *worker) do(command string, raw []byte) *Obj {
	answer := make(chan *Obj, 1)
	w.jobs <- job{command: command, raw: raw, answer: answer}
	return <-answer
}
