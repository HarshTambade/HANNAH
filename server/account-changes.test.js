const assert = require("node:assert/strict");
const { once } = require("node:events");
const { test, before, after } = require("node:test");

// Live sync's change feed (account-changes.js) on SQLite; account-changes.pglite.test.js runs it on Postgres.
process.env.NODE_ENV = "test";
process.env.HANNAH_API_TOKEN = "account-changes-test-token-0123456789-abcdefgh";
const pglite = process.env.HANNAH_TEST_DB === "pglite";
process.env.DATABASE_URL = pglite ? "postgres://pglite.local/hannah" : "sqlite::memory:";
process.env.HANNAH_VAULT_KEY = "c".repeat(64);

let server;
let baseUrl;

before(async () => {
  if (pglite) await require("./db").useDatabase(await require("./db/pglite-adapter").createPgliteAdapter());
  const app = require("./index");
  server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  baseUrl = `http://127.0.0.1:${server.address().port}`;
});

after(async () => {
  server?.close();
  await require("./db").resetDatabase();
});

async function signUp(email) {
  const response = await fetch(`${baseUrl}/api/account/register`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ email, password: "correct horse battery" }) });
  assert.equal(response.status, 200, await response.clone().text());
  return response.headers.get("set-cookie").split(";")[0];
}

function as(cookie) {
  const call = async (path, init = {}) => {
    const response = await fetch(`${baseUrl}/api${path}`, { ...init, headers: { "Content-Type": "application/json", Cookie: cookie, ...(init.headers || {}) } });
    return { status: response.status, body: await response.json() };
  };
  return {
    changes: (query = "") => call(`/account/changes${query}`),
    write: (namespace, value, baseVersion) => call(`/account/data/${namespace}`, { method: "PUT", body: JSON.stringify({ value, baseVersion }) }),
    task: (id, body) => call(`/account/tasks/${id}`, { method: "PUT", body: JSON.stringify({ deviceId: "laptop-device-0001", deviceName: "MacBook", ...body }) }),
  };
}

test("each account-data write bumps the sequence and names its namespace and version", async () => {
  const me = as(await signUp("changes@example.com"));
  const start = await me.changes();
  assert.deepEqual(start.body, { seq: 0, namespaces: [] });

  const written = await me.write("memories", [{ id: "m1", content: "Likes tea" }], 0);
  assert.equal(written.status, 200);
  assert.equal(written.body.seq, 1);
  await me.write("knowledge", [{ id: "k1", title: "Trip notes", chunks: [] }], 0);
  await me.write("memories", [{ id: "m1", content: "Likes green tea" }], 1);

  const all = await me.changes("?since=0&wait=0");
  assert.equal(all.body.seq, 3);
  assert.deepEqual(all.body.namespaces.sort(), ["knowledge", "memories"]);
  assert.deepEqual(all.body.versions, { knowledge: 1, memories: 2 });
  const later = await me.changes("?since=2&wait=0");
  assert.deepEqual(later.body.namespaces, ["memories"]);

  // A refused (stale) write changes nothing, so it doesn't bump.
  assert.equal((await me.write("memories", [], 1)).status, 409);
  const quiet = await me.changes("?since=3&wait=0");
  assert.deepEqual(quiet.body, { seq: 3, namespaces: [] });
});

test("a waiting poll answers within seconds of a write from another device", async () => {
  const cookie = await signUp("longpoll@example.com");
  const phone = as(cookie);
  const laptop = as(cookie);
  const { seq } = (await phone.changes()).body;
  const startedAt = Date.now();
  const waiting = phone.changes(`?since=${seq}&wait=10`);
  await new Promise((resolve) => setTimeout(resolve, 300));
  assert.equal((await laptop.write("preferences", { "hannah.companion.prefs": "{\"display\":\"2d\"}" }, 0)).status, 200);
  const answer = await waiting;
  const took = Date.now() - startedAt;
  assert.equal(answer.status, 200);
  assert.deepEqual(answer.body.namespaces, ["preferences"]);
  assert.equal(answer.body.seq, seq + 1);
  assert.ok(took < 4_000, `answered after ${took} ms`);
});

test("with nothing new, a poll waits and answers with the same seq", async () => {
  const me = as(await signUp("quiet@example.com"));
  const startedAt = Date.now();
  const answer = await me.changes("?since=0&wait=1");
  assert.ok(Date.now() - startedAt >= 900, "it waited");
  assert.deepEqual(answer.body, { seq: 0, namespaces: [] });
});

test("device-task writes report deviceTasks; other accounts see nothing", async () => {
  const mine = as(await signUp("tasks-changes@example.com"));
  const theirs = as(await signUp("someone-else@example.com"));
  assert.equal((await mine.task("team-run-0001", { kind: "task", title: "Research flights", status: "running" })).status, 201);
  const seen = await mine.changes("?since=0&wait=0");
  assert.deepEqual(seen.body.namespaces, ["deviceTasks"]);
  assert.equal(seen.body.versions.deviceTasks, undefined);
  await mine.task("approval-0001", { kind: "approval", title: "Send the email?" });
  assert.equal((await mine.changes("?since=0&wait=0")).body.seq, 2);
  assert.deepEqual((await theirs.changes("?since=0&wait=0")).body, { seq: 0, namespaces: [] });
});

test("a seq ahead of the account (a reset database) asks for a full sync", async () => {
  const me = as(await signUp("reset@example.com"));
  const answer = await me.changes("?since=50&wait=0");
  assert.equal(answer.body.reset, true);
  assert.equal(answer.body.seq, 0);
  assert.ok(answer.body.namespaces.includes("memories") && answer.body.namespaces.includes("deviceTasks") && answer.body.namespaces.includes("knowledge"));
});

test("needs a signed-in session and a valid since", async () => {
  const anonymous = await fetch(`${baseUrl}/api/account/changes`, { headers: { Authorization: `Bearer ${process.env.HANNAH_API_TOKEN}` } });
  assert.equal(anonymous.status, 401);
  const me = as(await signUp("bad-since@example.com"));
  assert.equal((await me.changes("?since=-1")).status, 400);
  assert.equal((await me.changes("?since=abc")).status, 400);
});

test("a device that hangs up stops the poll without breaking the server", async () => {
  const cookie = await signUp("hangup@example.com");
  const controller = new AbortController();
  const pending = fetch(`${baseUrl}/api/account/changes?since=0&wait=5`, { headers: { Cookie: cookie }, signal: controller.signal }).catch((error) => error);
  await new Promise((resolve) => setTimeout(resolve, 200));
  controller.abort();
  assert.equal((await pending).name, "AbortError");
  assert.equal((await as(cookie).changes()).status, 200);
});

test("account and server namespace lists stay in step", () => {
  const { SYNC_NAMESPACES } = require("./accounts");
  for (const name of ["knowledge", "graphEntities", "graphRelationships", "personalization", "userModel", "preferences", "plugins", "marketplace", "connectors", "researchHistory"]) {
    assert.ok(SYNC_NAMESPACES.has(name), name);
  }
});
