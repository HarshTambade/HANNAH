const assert = require("node:assert/strict");
const { once } = require("node:events");
const { test } = require("node:test");
const express = require("express");
const { compareVersions, isVersion, minimumVersion, versionHandler } = require("./app-version");

test("compares versions numerically, a pre-release before its release", () => {
  assert.equal(compareVersions("1.10.0", "1.9.3"), 1);
  assert.equal(compareVersions("v1.9.0", "1.9"), 0);
  assert.equal(compareVersions("1.9.0-beta.1", "1.9.0"), -1);
  assert.equal(compareVersions("1.8.9", "1.9.0-beta.1"), -1);
});

test("recognises versions", () => {
  for (const value of ["1.9.0", "v2", "1.9.0-beta.1"]) assert.equal(isVersion(value), true, value);
  for (const value of ["", "latest", "1.x", undefined, 3]) assert.equal(isVersion(value), false, String(value));
});

test("the floor is the configured version, never above the newest", () => {
  assert.equal(minimumVersion("1.9.0", undefined), "1.9.0");
  assert.equal(minimumVersion("1.9.0", ""), "1.9.0");
  assert.equal(minimumVersion("1.9.0", "soon"), "1.9.0");
  assert.equal(minimumVersion("1.9.0", "1.7.0"), "1.7.0");
  assert.equal(minimumVersion("1.9.0", " v1.8.2 "), "1.8.2");
  assert.equal(minimumVersion("1.9.0", "1.9.0"), "1.9.0");
  assert.equal(minimumVersion("1.9.0", "3.0.0"), "1.9.0");
});

test("GET /api/version answers the deploy's version and floor, uncached", async () => {
  const app = express();
  app.get("/api/version", versionHandler("1.9.0", { configured: "1.8.0" }));
  app.get("/api/version-default", versionHandler("1.9.0", { configured: "" }));
  const server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  const base = `http://127.0.0.1:${server.address().port}`;
  try {
    const response = await fetch(`${base}/api/version`);
    assert.equal(response.status, 200);
    assert.equal(response.headers.get("cache-control"), "no-store");
    assert.deepEqual(await response.json(), { version: "1.9.0", minVersion: "1.8.0" });
    assert.deepEqual(await (await fetch(`${base}/api/version-default`)).json(), { version: "1.9.0", minVersion: "1.9.0" });
  } finally {
    server.close();
  }
});
