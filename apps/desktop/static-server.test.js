const assert = require("node:assert/strict");
const fs = require("node:fs");
const { createServer, request } = require("node:http");
const os = require("node:os");
const path = require("node:path");
const { after, before, test } = require("node:test");
const { createFrontendRequestHandler } = require("./static-server");

let server;
let port;
let root;

function get(rawPath) {
  return new Promise((resolve, reject) => {
    const req = request({ host: "127.0.0.1", port, path: rawPath, method: "GET" }, (response) => {
      let body = "";
      response.setEncoding("utf8");
      response.on("data", (chunk) => { body += chunk; });
      response.on("end", () => resolve({ status: response.statusCode, body }));
    });
    req.on("error", reject);
    req.end();
  });
}

before(async () => {
  root = fs.mkdtempSync(path.join(os.tmpdir(), "hannah-desktop-static-"));
  fs.writeFileSync(path.join(root, "index.html"), "<!doctype html><title>index</title>");
  fs.writeFileSync(path.join(root, "app.js"), "console.log('app')");
  fs.writeFileSync(path.join(path.dirname(root), `${path.basename(root)}-secret.txt`), "secret");
  server = createServer(createFrontendRequestHandler(root));
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  port = server.address().port;
});

after(() => {
  server.close();
  fs.rmSync(root, { recursive: true, force: true });
  fs.rmSync(path.join(path.dirname(root), `${path.basename(root)}-secret.txt`), { force: true });
});

test("serves built assets and falls back to index.html for routes", async () => {
  assert.equal((await get("/app.js")).status, 200);
  const route = await get("/settings");
  assert.equal(route.status, 200);
  assert.match(route.body, /<title>index<\/title>/);
});

test("rejects an encoded NUL byte instead of crashing the process", async () => {
  // fs.readFile throws synchronously on NUL; before the guard this was an uncaught exception.
  assert.equal((await get("/%00")).status, 400);
  assert.equal((await get("/app.js%00.png")).status, 400);
  assert.equal((await get("/app.js")).status, 200);
});

test("refuses paths that resolve outside the web root", async () => {
  const response = await get(`/..%2f${path.basename(root)}-secret.txt`);
  assert.equal(response.status, 403);
});
