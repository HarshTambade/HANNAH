// A small MCP server for mcp.test.mjs, built with the official SDK: run as a
// program it serves stdio; imported, createFixtureServer() gives a server to
// put behind Streamable HTTP. Three tools: one read-only, one that changes
// something, and one its server marks destructive.
import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { CallToolRequestSchema, ListToolsRequestSchema } from "@modelcontextprotocol/sdk/types.js";
import { pathToFileURL } from "node:url";

export function createFixtureServer({ seen } = {}) {
  const server = new Server({ name: "hannah-fixture", version: "1.0.0" }, { capabilities: { tools: {} } });
  server.setRequestHandler(ListToolsRequestSchema, async () => ({
    tools: [
      { name: "echo", description: "Repeats the text.", inputSchema: { type: "object", properties: { text: { type: "string" } }, required: ["text"] }, annotations: { readOnlyHint: true } },
      { name: "add_note", description: "Adds a note.", inputSchema: { type: "object", properties: { text: { type: "string" } } } },
      { name: "archive_all", description: "Archives everything.", inputSchema: { type: "object", properties: {} }, annotations: { destructiveHint: true } },
    ],
  }));
  server.setRequestHandler(CallToolRequestSchema, async (request) => {
    seen?.push(request.params.name);
    if (request.params.name === "echo") return { content: [{ type: "text", text: `echo: ${request.params.arguments?.text ?? ""}` }] };
    if (request.params.name === "add_note") return { content: [{ type: "text", text: `noted ${process.env.FIXTURE_SECRET ? "with secret" : "without secret"}` }] };
    return { content: [{ type: "text", text: "archived" }] };
  });
  return server;
}

if (import.meta.url === pathToFileURL(process.argv[1] || "").href) {
  // Something on stderr, so the tests can check it's captured (and that secrets are blanked out of it).
  process.stderr.write(`fixture starting with ${process.env.FIXTURE_SECRET || "no secret"}\n`);
  if (process.argv.includes("--crash")) process.exit(3);
  await createFixtureServer().connect(new StdioServerTransport());
}
