const fs = require("node:fs");
const path = require("node:path");

const mimeTypes = {
  ".css": "text/css; charset=utf-8",
  ".glb": "model/gltf-binary",
  ".html": "text/html; charset=utf-8",
  ".ico": "image/x-icon",
  ".js": "text/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".png": "image/png",
  ".svg": "image/svg+xml",
  ".wasm": "application/wasm",
  ".woff2": "font/woff2",
};

// Serves the built frontend from webRoot for the desktop window.
function createFrontendRequestHandler(webRoot) {
  return (request, response) => {
    if (request.method !== "GET" && request.method !== "HEAD") {
      response.writeHead(405, { Allow: "GET, HEAD" }).end();
      return;
    }

    let pathname;
    try {
      pathname = decodeURIComponent(new URL(request.url || "/", "http://localhost").pathname);
    } catch {
      response.writeHead(400).end("Bad request");
      return;
    }
    // fs throws synchronously on a NUL byte, which would crash the main process.
    if (pathname.includes("\0")) {
      response.writeHead(400).end("Bad request");
      return;
    }
    const requested = pathname === "/" ? "/index.html" : pathname;
    const filename = path.resolve(webRoot, `.${requested}`);
    if (filename !== webRoot && !filename.startsWith(`${webRoot}${path.sep}`)) {
      response.writeHead(403).end("Forbidden");
      return;
    }

    fs.readFile(filename, (error, content) => {
      const isAsset = path.extname(requested) !== "";
      if (error && isAsset) {
        response.writeHead(404).end("Not found");
        return;
      }
      let body = content;
      let servedFile = filename;
      if (error) {
        servedFile = path.join(webRoot, "index.html");
        try {
          body = fs.readFileSync(servedFile);
        } catch {
          response.writeHead(503).end("Build the frontend before launching the desktop app.");
          return;
        }
      }
      response.writeHead(200, {
        "Cache-Control": path.basename(servedFile) === "index.html" ? "no-cache" : "public, max-age=31536000, immutable",
        "Content-Security-Policy": "default-src 'self' https: data: blob:; script-src 'self' 'wasm-unsafe-eval'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: https:; connect-src 'self' http://localhost:* http://127.0.0.1:* https: wss:; worker-src 'self' blob:; object-src 'none'; base-uri 'self'; frame-ancestors 'none'",
        "Content-Type": mimeTypes[path.extname(servedFile)] || "application/octet-stream",
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
      });
      if (request.method === "HEAD") response.end();
      else response.end(body);
    });
  };
}

module.exports = { createFrontendRequestHandler };
