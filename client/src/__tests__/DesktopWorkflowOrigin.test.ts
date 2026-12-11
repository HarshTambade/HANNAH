import { describe, expect, it, vi } from "vitest";

// A workflow's coding task works through scopedDesktopTools. Its writes and commands are marked
// origin "workflow", so the plugin's policy asks for each one even when autopilot or a rule covers the folder.
const calls: Array<Record<string, unknown>> = [];
const plugin = {
  listFolders: async () => ({ folders: [{ id: "f1", name: "project", path: "/p", access: "read-write" }] }),
  writeFile: async (options: Record<string, unknown>) => { calls.push(options); return { folder: "project", path: "a.txt", bytesWritten: 1, created: true }; },
  runCommand: async (options: Record<string, unknown>) => { calls.push(options); return { folder: "project", command: "npm test", cwd: ".", exitCode: 0, stdout: "", stderr: "", truncated: false, timedOut: false, durationMs: 1 }; },
};
vi.mock("@capacitor/core", () => ({ Capacitor: { isNativePlatform: () => false, getPlatform: () => "electron" }, registerPlugin: () => plugin }));

describe("workflow coding tasks", () => {
  it("mark every write and command as a workflow's, and the model can't take the mark off", async () => {
    const { scopedDesktopTools } = await import("../services/DesktopFiles");
    const tools = scopedDesktopTools({ id: "f1", name: "project", access: "read-write" }, { allowCommands: true });
    await tools.find((tool) => tool.name === "desktop_write_file")!.execute({ path: "a.txt", content: "x", origin: "chat" });
    await tools.find((tool) => tool.name === "desktop_run_command")!.execute({ command: "npm test" });
    expect(calls.map((call) => call.origin)).toEqual(["workflow", "workflow"]);
  });
});
