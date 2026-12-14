// node --test electron-performance.test.mjs (Node strips the TypeScript types itself).
import assert from "node:assert/strict";
import test from "node:test";
import { decideHardwareAcceleration, deferUntilLoaded, gpuFallbackRecord, isGpuCrash, parseGpuFallbackRecord } from "./electron-performance.ts";

test("only a GPU process that crashed counts, not a clean exit, a kill from outside or another process", () => {
  for (const reason of ["crashed", "abnormal-exit", "oom", "launch-failed", "integrity-failure", "memory-eviction"]) assert.ok(isGpuCrash({ type: "GPU", reason }), reason);
  assert.ok(!isGpuCrash({ type: "GPU", reason: "clean-exit" }));
  assert.ok(!isGpuCrash({ type: "GPU", reason: "killed" }));
  assert.ok(!isGpuCrash({ type: "Utility", reason: "crashed" }));
  assert.deepEqual(gpuFallbackRecord({ type: "GPU", reason: "crashed" }, "2.1.0", 42), { version: "2.1.0", reason: "crashed", at: 42 });
});

test("acceleration stays on with nothing saved and no override", () => {
  assert.deepEqual(decideHardwareAcceleration({ argv: ["hannah.exe"], env: {}, record: null, version: "2.1.0" }), { disable: false, why: null, forgetRecord: false });
  assert.equal(decideHardwareAcceleration({ argv: [], env: { HANNAH_DISABLE_GPU: "0" }, record: null, version: "2.1.0" }).disable, false);
});

test("HANNAH_DISABLE_GPU=1 and --disable-gpu turn it off", () => {
  for (const value of ["1", "true", " TRUE "]) assert.equal(decideHardwareAcceleration({ argv: [], env: { HANNAH_DISABLE_GPU: value }, record: null, version: "2.1.0" }).why, "env");
  assert.equal(decideHardwareAcceleration({ argv: ["hannah.exe", "--disable-gpu"], env: {}, record: null, version: "2.1.0" }).why, "flag");
});

test("a crash in this version turns it off until the version changes", () => {
  const record = gpuFallbackRecord({ type: "GPU", reason: "crashed" }, "2.1.0", 1);
  assert.deepEqual(decideHardwareAcceleration({ argv: [], env: {}, record, version: "2.1.0" }), { disable: true, why: "crash", forgetRecord: false });
  // An update gets a fresh try, and the old record goes.
  assert.deepEqual(decideHardwareAcceleration({ argv: [], env: {}, record, version: "2.2.0" }), { disable: false, why: null, forgetRecord: true });
  // A damaged record is forgotten too.
  assert.deepEqual(decideHardwareAcceleration({ argv: [], env: {}, record: { reason: 5 }, version: "2.1.0" }), { disable: false, why: null, forgetRecord: true });
  assert.equal(parseGpuFallbackRecord("crashed"), null);
  // The override still wins, and an old record is still cleaned up.
  assert.deepEqual(decideHardwareAcceleration({ argv: [], env: { HANNAH_DISABLE_GPU: "1" }, record, version: "3.0.0" }), { disable: true, why: "env", forgetRecord: true });
});

function fakeTimers() {
  const timers = [];
  return {
    timers,
    setTimer: (callback, ms) => { const timer = { callback, ms, cleared: false }; timers.push(timer); return timer; },
    clearTimer: (timer) => { timer.cleared = true; },
    fire: (timer) => { if (!timer.cleared) timer.callback(); },
  };
}

test("deferred startup work runs once, a short while after the page loads", () => {
  const clock = fakeTimers();
  let runs = 0;
  const gate = deferUntilLoaded(() => { runs += 1; }, { delayMs: 5_000, fallbackMs: 60_000, setTimer: clock.setTimer, clearTimer: clock.clearTimer });
  assert.equal(runs, 0);
  gate.loaded();
  gate.loaded(); // a second window or a reload doesn't schedule it again
  assert.equal(clock.timers.length, 2);
  assert.equal(clock.timers[1].ms, 5_000);
  clock.fire(clock.timers[1]);
  assert.equal(runs, 1);
  assert.ok(clock.timers[0].cleared, "the fallback is cancelled");
  clock.fire(clock.timers[0]);
  gate.loaded();
  assert.equal(runs, 1);
});

test("deferred startup work still runs when the page never loads", () => {
  const clock = fakeTimers();
  let runs = 0;
  const gate = deferUntilLoaded(() => { runs += 1; }, { delayMs: 5_000, fallbackMs: 60_000, setTimer: clock.setTimer, clearTimer: clock.clearTimer });
  assert.equal(clock.timers[0].ms, 60_000);
  clock.fire(clock.timers[0]);
  assert.equal(runs, 1);
  gate.loaded();
  assert.equal(clock.timers.length, 1, "nothing more is scheduled once it ran");
});
