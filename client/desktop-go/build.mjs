#!/usr/bin/env node
/**
 * Builds HANNAH Lite for Windows: bin/HANNAH-Windows-Lite.exe.
 *
 *   npm run desktop:lite                    (in client/: builds the web client, then runs this)
 *   node desktop-go/build.mjs               (uses an existing client/dist)
 *
 * 1. Packs client/dist into frontend/dist/client.zip with tools/packclient (go:embed can't
 *    reach outside this folder, and the zip takes a third of the space). It leaves out source
 *    maps and the large optional files (the 3D avatar, the Draco decoder, the wake-word and
 *    in-browser model workers, ~30 MB); the shell fetches those from the HANNAH website when
 *    the page first asks for them, and WebView2 caches them.
 * 2. Writes the Windows resources (icon, manifest, version) as rsrc_windows_amd64.syso
 *    with tools/gensyso (pure Go).
 * 3. Cross-compiles with CGO off, so it builds on Windows, macOS or Linux.
 *
 * Environment: GO (the go binary, default "go"), HANNAH_LITE_VERSION (default:
 * client/package.json's version), HANNAH_SERVER_URL (the build's default server;
 * the app's default is https://hannah.eliteforums.in), GOARCH (amd64 or arm64).
 */
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, readdirSync, rmSync, statSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const client = resolve(here, "..");
const dist = join(client, "dist");
const embedded = join(here, "frontend", "dist");
const go = process.env.GO || "go";
const arch = process.env.GOARCH || "amd64";
const version = (process.env.HANNAH_LITE_VERSION || JSON.parse(readFileSync(join(client, "package.json"), "utf8")).version).replace(/^v/, "");
const server = (process.env.HANNAH_SERVER_URL || "").trim();
const output = join(here, "bin", arch === "amd64" ? "HANNAH-Windows-Lite.exe" : `HANNAH-Windows-Lite-${arch}.exe`);

if (!/^\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?$/.test(version)) throw new Error(`Not a release version: ${version}`);
if (server && !/^https:\/\/[^/\s]+$|^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/.test(server)) throw new Error(`HANNAH_SERVER_URL must be https://host: ${server}`);
if (!existsSync(join(dist, "index.html"))) {
  console.error("client/dist/index.html is missing. Build the client first (npm run build in client/), or run npm run desktop:lite.");
  process.exit(1);
}

const run = (args, env = {}) => execFileSync(go, args, { cwd: here, stdio: "inherit", env: { ...process.env, ...env } });

// 1. The web client, packed (an older unpacked copy is removed).
for (const name of readdirSync(embedded)) if (name !== ".gitkeep") rmSync(join(embedded, name), { recursive: true, force: true });
mkdirSync(embedded, { recursive: true });
run(["run", "./tools/packclient", "-src", dist, "-out", join(embedded, "client.zip")]);

// 2. Icon, manifest and version information.
run(["run", "./tools/gensyso", "-icon", join(client, "electron-assets", "icons", "icon.ico"), "-version", version, "-arch", arch, "-out", `rsrc_windows_${arch}.syso`]);

// 3. The executable.
const ldflags = ["-s", "-w", "-H", "windowsgui", `-X main.version=${version}`];
if (server) ldflags.push(`-X main.defaultServer=${server}`);
mkdirSync(dirname(output), { recursive: true });
run(["build", "-tags", "production", "-trimpath", "-ldflags", ldflags.join(" "), "-o", output, "."], { GOOS: "windows", GOARCH: arch, CGO_ENABLED: "0" });

const megabytes = (statSync(output).size / 1024 / 1024).toFixed(1);
console.log(`Built ${output} (HANNAH Lite ${version}, ${megabytes} MB)`);
