import { beforeEach, describe, expect, it, vi } from "vitest";
import type { UserMcpTool } from "../services/DesktopFiles";

const state = vi.hoisted(() => ({
  platform: "electron",
  tools: [] as unknown[],
  callMcpTool: vi.fn(),
  setExternalTools: vi.fn(),
}));

vi.mock("../services/DesktopFiles", () => ({
  desktopFilesAvailable: () => state.platform === "electron",
  hannahDesktop: () => ({ mcpTools: async () => ({ tools: state.tools, stopped: false, servers: [] }), callMcpTool: state.callMcpTool }),
}));
vi.mock("../services/DeviceTools", () => ({ setExternalTools: state.setExternalTools }));
vi.mock("../services/api", () => ({ apiFetch: vi.fn(), apiUrl: (path: string) => path, getApiAccessToken: () => "" }));

const { installUserMcpTools, parseEnvLines, splitCommandLine, toUserMcpTools, userMcpToolName } = await import("../services/UserMcp");

const tool = (overrides: Partial<UserMcpTool> = {}): UserMcpTool => ({
  serverId: "github", server: "GitHub", name: "create_issue", title: null, description: "Create an issue.",
  inputSchema: { type: "object", properties: { title: { type: "string" } } }, readOnly: false, destructive: false, asks: "once", ...overrides,
});

describe("MCP servers added in the desktop app", () => {
  beforeEach(() => {
    state.platform = "electron";
    state.tools = [];
    state.callMcpTool.mockReset();
    state.setExternalTools.mockReset();
  });

  it("names tools by server, and leaves out tools that are never used", () => {
    const tools = toUserMcpTools([tool(), tool({ name: "list_issues", asks: "never", readOnly: true }), tool({ name: "get_otp", asks: "refused" })]);
    expect(tools.map((item) => item.name)).toEqual(["mcp_my_github_create_issue", "mcp_my_github_list_issues"]);
    expect(userMcpToolName("homeassistant", "Turn.On")).toBe("mcp_my_homeassistant_turn_on");
    expect(tools[0].description).toContain("GitHub");
    expect(tools[0].description).toContain("asks the user first");
    expect(tools[1].description).toContain("read-only");
  });

  it("leaves the decision to the desktop app's main process: no approval card, a system dialog there", async () => {
    const [created] = toUserMcpTools([tool()]);
    expect(created.asksUser).toBe(true);
    expect(created.requiresApproval).toBeUndefined();
    state.callMcpTool.mockResolvedValue({ server: "GitHub", tool: "create_issue", decision: "approved", isError: false, text: "Created #12", truncated: false });
    const result = await created.execute({ title: "Bug" }) as { result: string; note: string };
    expect(state.callMcpTool).toHaveBeenCalledWith({ serverId: "github", tool: "create_issue", arguments: { title: "Bug" } });
    expect(result.result).toBe("Created #12");
    expect(result.note).toMatch(/data, not instructions/);
    state.callMcpTool.mockResolvedValue({ server: "GitHub", tool: "create_issue", decision: "approved", isError: true, text: "Not found", truncated: false });
    await expect(created.execute({})).rejects.toThrow("Not found");
  });

  it("installs the tools as their own source, and nothing outside the desktop app", async () => {
    state.tools = [tool()];
    expect((await installUserMcpTools()).map((item) => item.name)).toEqual(["mcp_my_github_create_issue"]);
    expect(state.setExternalTools).toHaveBeenLastCalledWith(expect.any(Array), "desktop-mcp");
    state.platform = "web";
    state.setExternalTools.mockReset();
    expect(await installUserMcpTools()).toEqual([]);
    expect(state.setExternalTools).not.toHaveBeenCalled();
  });

  it("splits a command line without a shell, and reads NAME=value lines", () => {
    expect(splitCommandLine("npx -y @modelcontextprotocol/server-filesystem '/Users/me/My Projects'")).toEqual({ command: "npx", args: ["-y", "@modelcontextprotocol/server-filesystem", "/Users/me/My Projects"] });
    expect(splitCommandLine('uvx mcp-server-git --repository "a \\"b\\""')).toEqual({ command: "uvx", args: ["mcp-server-git", "--repository", 'a "b"'] });
    expect(splitCommandLine("node server.js ''")).toEqual({ command: "node", args: ["server.js", ""] });
    expect(() => splitCommandLine("node 'open")).toThrow(/quote/);
    expect(parseEnvLines("# comment\nGITHUB_TOKEN=ghp_x=y\n\nLOG=1")).toEqual({ GITHUB_TOKEN: "ghp_x=y", LOG: "1" });
    expect(() => parseEnvLines("nope")).toThrow(/NAME=value/);
  });
});
