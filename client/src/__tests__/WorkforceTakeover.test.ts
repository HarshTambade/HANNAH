import { beforeEach, describe, expect, it, vi } from "vitest";

const calls: Array<{ url: string; method: string; body: unknown }> = [];
let reply: { status: number; body: unknown } = { status: 200, body: {} };

vi.mock("../services/api", () => ({
  apiUrl: (path: string) => path,
  apiFetch: vi.fn(async (input: string, init: RequestInit = {}) => {
    calls.push({ url: String(input), method: init.method || "GET", body: init.body ? JSON.parse(String(init.body)) : undefined });
    return new Response(JSON.stringify(reply.body), { status: reply.status, headers: { "content-type": "application/json" } });
  }),
}));

import workforce from "../services/Workforce";

beforeEach(() => {
  calls.length = 0;
  reply = { status: 200, body: {} };
});

describe("task takeover and the assistant pause in the workforce client", () => {
  it("stops a task with a reason, or without one", async () => {
    reply = { status: 200, body: { task: { id: "task_1", status: "cancelled" }, note: "Stopping.", released: { localJobsCancelled: 1, approvalsClosed: 0, sessionsEnded: 0 } } };
    const stopped = await workforce.taskStop("task_1", "Wrong brief");
    expect(calls[0]).toEqual({ url: "/api/workforce/tasks/task_1/stop", method: "POST", body: { reason: "Wrong brief" } });
    expect(stopped.task.status).toBe("cancelled");
    expect(stopped.released.localJobsCancelled).toBe(1);
    await workforce.taskStop("task_1");
    expect(calls[1].body).toEqual({});
  });

  it("pauses and resumes a single task through the status endpoint", async () => {
    reply = { status: 200, body: { task: { id: "task_2", status: "paused" }, note: "Pausing." } };
    const paused = await workforce.taskSetStatus("task_2", "paused");
    expect(calls[0]).toEqual({ url: "/api/workforce/tasks/task_2/status", method: "POST", body: { status: "paused" } });
    expect(paused.note).toBe("Pausing.");
    await workforce.taskSetStatus("task_2", "queued");
    expect(calls[1].body).toEqual({ status: "queued" });
  });

  it("reads a task's full record for the inspect view", async () => {
    reply = { status: 200, body: { task: { id: "task_3" }, plan: { kind: "skill", steps: [{ index: 1, id: "s1", title: "One", action: "file.write", irreversible: false, state: "completed" }] }, events: [], approvals: [], localJobs: [], artifacts: [], children: [], handoffs: [], progress: { completed: ["s1"] }, controls: { pause: false, resume: true, stop: true, run: true }, assistant: { paused: false, reason: "", since: null, updatedAt: null } } };
    const view = await workforce.taskInspect("task_3");
    expect(calls[0]).toEqual({ url: "/api/workforce/tasks/task_3/inspect", method: "GET", body: undefined });
    expect(view.plan.steps[0].state).toBe("completed");
    expect(view.controls.resume).toBe(true);
  });

  it("reads and sets the account pause", async () => {
    reply = { status: 200, body: { paused: false, reason: "", since: null, updatedAt: null, heldTasks: 0 } };
    expect((await workforce.pauseGet()).paused).toBe(false);
    expect(calls[0]).toEqual({ url: "/api/workforce/pause", method: "GET", body: undefined });
    reply = { status: 200, body: { paused: true, reason: "Away", since: 1, updatedAt: 1 } };
    const on = await workforce.pauseSet(true, "Away");
    expect(calls[1]).toEqual({ url: "/api/workforce/pause", method: "POST", body: { paused: true, reason: "Away" } });
    expect(on.paused).toBe(true);
    await workforce.pauseSet(false);
    expect(calls[2].body).toEqual({ paused: false });
  });

  it("surfaces the server's refusal with its status", async () => {
    reply = { status: 403, body: { error: "Only a signed-in person can resume the assistants.", reason: "person-required" } };
    await expect(workforce.pauseSet(false)).rejects.toMatchObject({ message: "Only a signed-in person can resume the assistants.", status: 403 });
    reply = { status: 404, body: { error: "That task doesn't exist.", reason: "not-found" } };
    await expect(workforce.taskInspect("task_other")).rejects.toMatchObject({ status: 404 });
  });
});
