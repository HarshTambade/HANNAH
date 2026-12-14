#!/usr/bin/env node
// A stand-in for hannah-control.exe serve (client/native/windows-control-go) in the tests
// (windows-native.test.mjs): the same JSON-lines protocol, one request per line on stdin
// ({id, command, args}), one answer per line on stdout ({id, ok, ...}). Commands that exist only
// here make it misbehave on purpose:
//   status          {ok, platform, accessibility, helper: "go", pid}
//   echo            {ok, args, ascii: whether the request line was plain ASCII, pid}
//   delay           answers after args.ms (so answers can come out of order)
//   hang            never answers
//   crash           exits at once (code 3)
//   fallback        {ok: false, code: "HELPER_FALLBACK"}
//   anything else   {ok: false, code: "CHANGED"}
import { createInterface } from "node:readline";

if (process.argv[2] !== "serve") {
  process.stdout.write(`${JSON.stringify({ ok: false, code: "USAGE", error: "serve only" })}\n`);
  process.exit(1);
}
const reply = (id, body) => process.stdout.write(`${JSON.stringify({ id, ...body })}\n`);
const lines = createInterface({ input: process.stdin });
lines.on("line", (line) => {
  const { id, command, args = {} } = JSON.parse(line);
  switch (command) {
    case "status": return reply(id, { ok: true, platform: "win32", accessibility: true, helper: "go", pid: process.pid });
    case "echo": return reply(id, { ok: true, args, ascii: /^[\x20-\x7e]*$/.test(line), pid: process.pid });
    case "delay": return void setTimeout(() => reply(id, { ok: true, args, pid: process.pid }), args.ms);
    case "hang": return undefined;
    case "crash": return process.exit(3);
    case "fallback": return reply(id, { ok: false, code: "HELPER_FALLBACK", error: "This request needs HANNAH's PowerShell helper on this computer." });
    default: return reply(id, { ok: false, code: "CHANGED", error: "The interface changed." });
  }
});
// End of input: the app closed the pipe (idle or quitting).
lines.on("close", () => process.exit(0));
