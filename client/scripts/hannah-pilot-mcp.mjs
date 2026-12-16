#!/usr/bin/env node
// HANNAH Pilot over MCP, for agents that start MCP servers as a command (stdio):
//
//   claude mcp add hannah -- node /path/to/hannah-pilot-mcp.mjs
//
// It relays each JSON-RPC line to the HANNAH desktop app's own MCP endpoint on
// 127.0.0.1 (Settings → Pilot → MCP), with the token the app keeps in its
// settings folder. It holds no tools itself: the app answers everything, through
// the same safety gate and mode. Self-contained (Node 18+, no packages), so the
// file can be copied anywhere.
//
// Where the app keeps pilot-mcp.json (HANNAH_PILOT_MCP_CONFIG overrides):
//   macOS    ~/Library/Application Support/HANNAH/pilot-mcp.json
//   Windows  %APPDATA%\HANNAH\pilot-mcp.json
//   Linux    ${XDG_CONFIG_HOME:-~/.config}/HANNAH/pilot-mcp.json
import { readFileSync, realpathSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import readline from "node:readline";
import { fileURLToPath } from "node:url";

const REQUEST_MS = 130_000;
const APP_FOLDERS = ["HANNAH", "hannah-companion-client", "hannah"];

export function configCandidates({ env = process.env, platform = process.platform, home = os.homedir() } = {}) {
  if (env.HANNAH_PILOT_MCP_CONFIG) return [env.HANNAH_PILOT_MCP_CONFIG];
  const base = platform === "darwin" ? path.join(home, "Library", "Application Support")
    : platform === "win32" ? (env.APPDATA || path.join(home, "AppData", "Roaming"))
      : (env.XDG_CONFIG_HOME || path.join(home, ".config"));
  return APP_FOLDERS.map((folder) => path.join(base, folder, "pilot-mcp.json"));
}

class RelayError extends Error {}

function readConfig() {
  for (const file of configCandidates()) {
    let text;
    try {
      text = readFileSync(file, "utf8");
    } catch {
      continue;
    }
    let config;
    try {
      config = JSON.parse(text);
    } catch {
      throw new RelayError(`HANNAH's MCP settings (${file}) couldn't be read. Turn MCP off and on again in HANNAH → Settings → Pilot → MCP.`);
    }
    if (config?.enabled !== true) throw new RelayError("HANNAH Pilot's MCP server is turned off. Turn it on in HANNAH → Settings → Pilot → MCP.");
    const port = Number(config.listeningPort || config.port);
    if (!Number.isInteger(port) || port < 1 || port > 65535 || typeof config.token !== "string" || !config.token) {
      throw new RelayError("HANNAH Pilot's MCP server isn't listening. Open HANNAH and check Settings → Pilot → MCP.");
    }
    return { port, token: config.token };
  }
  throw new RelayError("HANNAH Pilot's MCP server isn't set up on this computer. Install and open the HANNAH desktop app, then turn it on in Settings → Pilot → MCP (or set HANNAH_PILOT_MCP_CONFIG to its pilot-mcp.json).");
}

async function relayOnce(message, config) {
  let response;
  try {
    response = await fetch(`http://127.0.0.1:${config.port}/mcp`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json, text/event-stream", Authorization: `Bearer ${config.token}` },
      body: JSON.stringify(message),
      redirect: "error",
      signal: AbortSignal.timeout(REQUEST_MS),
    });
  } catch (error) {
    if (error?.name === "TimeoutError") throw new RelayError("HANNAH didn't answer in time. Check hannah_tasks.");
    throw new RelayError(`HANNAH isn't running (nothing answered on 127.0.0.1:${config.port}). Open the HANNAH desktop app with Settings → Pilot → MCP turned on.`);
  }
  return response;
}

/** One message to the app; the reply line to print, or null for notifications. */
export async function relay(message) {
  const isRequest = message && typeof message === "object" && "id" in message && message.id !== null && typeof message.method === "string";
  const fail = (text) => (isRequest ? { jsonrpc: "2.0", id: message.id, error: { code: -32000, message: text } } : null);
  try {
    let response = await relayOnce(message, readConfig());
    // The token may have been rotated since the last read: read it once more.
    if (response.status === 401) response = await relayOnce(message, readConfig());
    if (response.status === 401) return fail("HANNAH refused the token. Rotate or copy it again in HANNAH → Settings → Pilot → MCP.");
    if (response.status === 202 || !isRequest) return null;
    const body = await response.json().catch(() => null);
    if (body && typeof body === "object" && (body.result !== undefined || body.error !== undefined)) return body;
    return fail(body?.error && typeof body.error === "string" ? body.error : `HANNAH answered with HTTP ${response.status}.`);
  } catch (error) {
    return fail(error instanceof RelayError ? error.message : `HANNAH couldn't be reached: ${error?.message ?? error}`);
  }
}

function main() {
  const input = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
  const write = (reply) => { if (reply) process.stdout.write(`${JSON.stringify(reply)}\n`); };
  let open = 0;
  let closed = false;
  const finish = () => { if (closed && open === 0) process.exit(0); };
  input.on("line", (line) => {
    if (!line.trim()) return;
    let message;
    try {
      message = JSON.parse(line);
    } catch {
      write({ jsonrpc: "2.0", id: null, error: { code: -32700, message: "Parse error." } });
      return;
    }
    open += 1;
    void relay(message).then(write, () => undefined).finally(() => { open -= 1; finish(); });
  });
  input.on("close", () => { closed = true; finish(); });
}

// Run as a program (also through an npm bin link), not when imported.
const invokedDirectly = (() => {
  try {
    return Boolean(process.argv[1]) && realpathSync(process.argv[1]) === realpathSync(fileURLToPath(import.meta.url));
  } catch {
    return false;
  }
})();
if (invokedDirectly) main();
