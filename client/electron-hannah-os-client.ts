// The desktop app's connection to the HANNAH OS Intelligence Service (Electron main process).
// Copied to client/electron/ with src/services/hannahOSProtocol.ts by
// scripts/prepare-electron-release.mjs; no Electron import, so the tests run it
// against a real Unix socket.
import { existsSync, statSync } from "node:fs";
import net from "node:net";
import path from "node:path";
import {
  encodeRequest, LineDecoder, LONG_METHODS, METHOD_TIMEOUT_MS, parseAnswer, ProtocolError, validateCall,
  type BridgeAnswer, type IntelligenceMethod,
} from "./src/services/hannahOSProtocol";

/** hannah_os/api.py intelligence_socket(): $HANNAH_OS_INTELLIGENCE_SOCKET, else $XDG_RUNTIME_DIR/hannah/intelligence.sock. */
export function intelligenceSocketPath(env: NodeJS.ProcessEnv = process.env, uid = typeof process.getuid === "function" ? process.getuid() : null): string | null {
  if (env.HANNAH_OS_INTELLIGENCE_SOCKET) return env.HANNAH_OS_INTELLIGENCE_SOCKET;
  const runtime = env.XDG_RUNTIME_DIR || (uid !== null ? path.join(env.HANNAH_OS_RUNTIME_DIR || "/run/hannah", "user", String(uid)) : null);
  return runtime ? path.join(runtime, "hannah", "intelligence.sock") : null;
}

/** A socket file is there to connect to. */
export function socketExists(socketPath: string | null) {
  if (!socketPath || !existsSync(socketPath)) return false;
  try {
    return statSync(socketPath).isSocket();
  } catch {
    return false;
  }
}

type Pending = { resolve: (answer: BridgeAnswer) => void; timer: ReturnType<typeof setTimeout> };

/**
 * One connection, any number of calls in flight, each with its own id and
 * timeout. A closed or broken connection fails the calls waiting on it and is
 * opened again by the next call.
 */
export class RpcConnection {
  private socket: net.Socket | null = null;
  private connecting: Promise<net.Socket> | null = null;
  private readonly pending = new Map<number, Pending>();
  private readonly decoder = new LineDecoder();
  private nextId = 0;

  constructor(private readonly socketPath: string, private readonly connectTimeoutMs = 3000) {}

  get inFlight() {
    return this.pending.size;
  }

  private connect(): Promise<net.Socket> {
    if (this.socket && !this.socket.destroyed) return Promise.resolve(this.socket);
    if (this.connecting) return this.connecting;
    this.connecting = new Promise<net.Socket>((resolve, reject) => {
      const socket = net.createConnection({ path: this.socketPath });
      socket.setEncoding("utf8");
      const timer = setTimeout(() => socket.destroy(new ProtocolError("not-connected", "HANNAH OS didn't accept the connection in time.")), this.connectTimeoutMs);
      socket.once("connect", () => {
        clearTimeout(timer);
        this.socket = socket;
        this.decoder.reset();
        resolve(socket);
      });
      socket.on("data", (chunk: string) => this.receive(socket, chunk));
      socket.on("error", (error) => {
        clearTimeout(timer);
        if (this.socket !== socket) reject(new ProtocolError("not-connected", `HANNAH OS isn't reachable (${(error as NodeJS.ErrnoException).code ?? error.message}).`));
      });
      socket.on("close", () => {
        clearTimeout(timer);
        if (this.socket === socket) this.socket = null;
        this.failAll({ code: "not-connected", message: "The connection to HANNAH OS closed before it answered." });
      });
    }).finally(() => {
      this.connecting = null;
    });
    return this.connecting;
  }

  private receive(socket: net.Socket, chunk: string) {
    let lines: string[];
    try {
      lines = this.decoder.push(chunk);
    } catch (error) {
      socket.destroy();
      this.failAll({ code: "too-large", message: error instanceof Error ? error.message : "HANNAH OS sent a message that was too large." });
      return;
    }
    for (const line of lines) {
      let answer;
      try {
        answer = parseAnswer(line);
      } catch {
        continue;
      }
      if (answer.id === null) {
        // An error the service couldn't tie to a request (it closes the connection after one).
        if ("error" in answer) this.failAll(answer.error);
        continue;
      }
      const waiting = this.pending.get(answer.id);
      if (!waiting) continue;
      this.pending.delete(answer.id);
      clearTimeout(waiting.timer);
      waiting.resolve("error" in answer ? { ok: false, error: answer.error } : { ok: true, result: answer.result });
    }
  }

  private failAll(error: { code: string; message: string }) {
    for (const [id, waiting] of this.pending) {
      clearTimeout(waiting.timer);
      waiting.resolve({ ok: false, error });
      this.pending.delete(id);
    }
  }

  /** Send one validated call. Never throws: failures come back as { ok: false, error }. */
  async call(method: IntelligenceMethod, params: Record<string, unknown>, timeoutMs = METHOD_TIMEOUT_MS[method]): Promise<BridgeAnswer> {
    let socket: net.Socket;
    try {
      socket = await this.connect();
    } catch (error) {
      return { ok: false, error: { code: "not-connected", message: error instanceof Error ? error.message : "HANNAH OS isn't reachable." } };
    }
    this.nextId = this.nextId >= Number.MAX_SAFE_INTEGER ? 1 : this.nextId + 1;
    const id = this.nextId;
    let line: string;
    try {
      line = encodeRequest(id, method, params);
    } catch (error) {
      return { ok: false, error: { code: error instanceof ProtocolError ? error.code : "bad-request", message: error instanceof Error ? error.message : "The request couldn't be sent." } };
    }
    return new Promise<BridgeAnswer>((resolve) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        resolve({ ok: false, error: { code: "timeout", message: `HANNAH OS didn't answer ${method} within ${Math.round(timeoutMs / 1000)} seconds.` } });
      }, timeoutMs);
      this.pending.set(id, { resolve, timer });
      socket.write(line, (error) => {
        if (!error) return;
        const waiting = this.pending.get(id);
        if (!waiting) return;
        this.pending.delete(id);
        clearTimeout(waiting.timer);
        resolve({ ok: false, error: { code: "not-connected", message: "The request couldn't be sent to HANNAH OS." } });
      });
    });
  }

  close() {
    this.socket?.destroy();
    this.socket = null;
  }
}

/**
 * The app's client: a shared connection for quick calls, and a connection of
 * its own for each long call (the service answers one connection's requests in
 * order, so a five-minute approval would otherwise hold up everything else).
 */
export class IntelligenceClient {
  private shared: RpcConnection | null = null;
  private sharedPath: string | null = null;

  constructor(private readonly resolvePath: () => string | null = () => intelligenceSocketPath()) {}

  available() {
    return socketExists(this.resolvePath());
  }

  /** Validate and send. Never throws. */
  async call(method: unknown, params: unknown): Promise<BridgeAnswer> {
    const checked = validateCall(method, params);
    if (!checked.ok) return { ok: false, error: { code: "invalid-params", message: checked.message } };
    const socketPath = this.resolvePath();
    if (!socketExists(socketPath)) return { ok: false, error: { code: "not-connected", message: "The HANNAH OS Intelligence Service isn't running for this user." } };
    const name = method as IntelligenceMethod;
    if (LONG_METHODS.has(name)) {
      const own = new RpcConnection(socketPath as string);
      try {
        return await own.call(name, checked.params);
      } finally {
        own.close();
      }
    }
    if (!this.shared || this.sharedPath !== socketPath) {
      this.shared?.close();
      this.shared = new RpcConnection(socketPath as string);
      this.sharedPath = socketPath;
    }
    return this.shared.call(name, checked.params);
  }

  close() {
    this.shared?.close();
    this.shared = null;
  }
}
