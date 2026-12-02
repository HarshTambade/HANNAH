import { describe, expect, it, vi } from "vitest";

// ApprovalCenter.watch: the companion sees that something waits for approval, without hosting the requests.
vi.mock("../services/DeviceTasks", () => ({ DeviceTasks: { requestApproval: async () => null } }));

const { ApprovalCenter } = await import("../services/ApprovalCenter");

describe("watching approvals", () => {
  it("sees requests come and go, isn't a host, and leaving declines nothing", async () => {
    const seen: number[] = [];
    const stop = ApprovalCenter.watch((requests) => seen.push(requests.length));
    expect(ApprovalCenter.hasHost()).toBe(false);
    const host = ApprovalCenter.attachHost(() => undefined);
    let answered: boolean | undefined;
    const pending = ApprovalCenter.request("files.move", "Move 3 files to Archive?").then((value) => { answered = value; });
    expect(seen.at(-1)).toBe(1);
    stop();
    await Promise.resolve();
    expect(answered, "a watcher leaving doesn't answer for the person").toBeUndefined();
    const id = (await new Promise<string>((resolve) => { const detach = ApprovalCenter.attachHost((requests) => { if (requests[0]) resolve(requests[0].id); }); detach(); }));
    ApprovalCenter.respond(id, true);
    await pending;
    expect(answered).toBe(true);
    expect(seen.at(-1), "stopped watchers hear nothing more").toBe(1);
    host();
  });
});
