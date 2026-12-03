"use strict";

// Universal search (search.js): the helpers and a stand-in database first,
// then the HTTP route on the real schema with two accounts. Runs on SQLite in
// memory, and on embedded Postgres through search.pglite.test.js.
const assert = require("node:assert/strict");
const { once } = require("node:events");
const test = require("node:test");

process.env.NODE_ENV = "test";
const pglite = process.env.HANNAH_TEST_DB === "pglite";
process.env.DATABASE_URL = pglite ? "postgres://pglite.local/hannah" : "sqlite::memory:";

const express = require("express");
const { getDatabase } = require("./db");
const search = require("./search");

// ---------- helpers and a stand-in database ----------

test("LIKE patterns escape %, _ and the escape character", () => {
  assert.equal(search.likePattern("50%"), "%50\\%%");
  assert.equal(search.likePattern("a_b"), "%a\\_b%");
  assert.equal(search.likePattern("c:\\x"), "%c:\\\\x%");
  assert.equal(search.likePattern("MiXeD"), "%mixed%");
});

test("kinds: all by default, in a fixed order, unknown ones refused", () => {
  assert.deepEqual(search.parseKinds(undefined), search.KINDS);
  assert.deepEqual(search.parseKinds(""), search.KINDS);
  assert.deepEqual(search.parseKinds("memory, task"), ["task", "memory"]);
  assert.deepEqual(search.parseKinds(["bot", "device"]), ["bot", "device"]);
  assert.throws(() => search.parseKinds("task,secrets"), (error) => error.status === 400 && /secrets/.test(error.message));
});

test("title matches rank exact, prefix, word prefix, contains, elsewhere", () => {
  assert.equal(search.matchRank("Invoice", "invoice"), 0);
  assert.equal(search.matchRank("Invoices due", "invoice"), 1);
  assert.equal(search.matchRank("Pay invoices", "invoice"), 2);
  assert.equal(search.matchRank("Reinvoice", "invoice"), 3);
  assert.equal(search.matchRank("Pay bills", "invoice"), 4);
});

/** A stand-in database: records every query and answers from canned rows per table. */
function stubDb(tables, { failOn = null } = {}) {
  const calls = [];
  return {
    calls,
    async query(sql, params) {
      calls.push({ sql, params });
      const table = /FROM (\w+)/.exec(sql)[1];
      if (failOn && table === failOn) throw Object.assign(new Error("boom"), { code: "XX000" });
      return { rows: tables[table] || [] };
    },
  };
}

test("every query is parameterized and scoped to the account", async () => {
  const db = stubDb({});
  await search.searchAccount(db, "u_me", { q: "it's 100%_done'; DROP TABLE x;--" });
  assert.equal(db.calls.length, search.KINDS.length);
  for (const call of db.calls) {
    assert.match(call.sql, /WHERE user_id = \$1/);
    assert.equal(call.params[0], "u_me");
    assert.doesNotMatch(call.sql, /DROP|100/);
  }
  const taskCall = db.calls.find((call) => /hannah_workforce_tasks/.test(call.sql));
  assert.equal(taskCall.params[1], "%it's 100\\%\\_done'; drop table x;--%");
  assert.match(taskCall.sql, /ESCAPE '\\'/);
  // Never the columns that hold keys or ciphertext.
  const deviceCall = db.calls.find((call) => /hannah_devices/.test(call.sql));
  assert.doesNotMatch(deviceCall.sql, /ciphertext|wrapped_key|key_id|settings|profile|\*/);
  assert.ok(!db.calls.some((call) => /hannah_workforce_secrets|hannah_credentials/.test(call.sql)));
  const memoryCall = db.calls.find((call) => /hannah_workforce_memory/.test(call.sql));
  assert.match(memoryCall.sql, /sensitive = 0/);
});

test("a kind that fails is reported unavailable and the rest still answer", async () => {
  const db = stubDb({ hannah_bots: [{ id: "b1", name: "Report writer", description: "", role: "", status: "active", updated_at: 1 }] }, { failOn: "hannah_workforce_tasks" });
  const errors = console.error;
  console.error = () => {};
  try {
    const result = await search.searchAccount(db, "u_me", { q: "report" });
    assert.equal(result.groups.task.status, "unavailable");
    assert.equal(result.groups.bot.status, "ok");
    assert.deepEqual(result.results.map((item) => item.id), ["b1"]);
  } finally {
    console.error = errors;
  }
});

test("a match only inside a secret is dropped and secrets are masked", async () => {
  const db = stubDb({
    hannah_workforce_tasks: [
      { id: "t1", title: "Rotate key", objective: "Old key was sk-proj-abcdefghijklmnopqrstuv", status: "queued", updated_at: 2 },
      { id: "t2", title: "Deploy", objective: "use sk-proj-abcdefghijklmnopqrstuv for now", status: "queued", updated_at: 1 },
    ],
  });
  const byKey = await search.searchAccount(db, "u_me", { q: "sk-proj-abc", kinds: ["task"] });
  assert.deepEqual(byKey.results, []);
  const byTitle = await search.searchAccount(db, "u_me", { q: "rotate", kinds: ["task"] });
  assert.equal(byTitle.results.length, 1);
  assert.doesNotMatch(JSON.stringify(byTitle), /abcdefghijkl/);
  assert.match(byTitle.results[0].snippet, /\[hidden secret\]/);
});

test("an empty query reads nothing", async () => {
  const db = stubDb({});
  assert.deepEqual(await search.searchAccount(db, "u_me", { q: "   " }), { query: "", results: [], groups: {} });
  assert.equal(db.calls.length, 0);
  await assert.rejects(search.searchAccount(db, "", { q: "x" }), (error) => error.status === 401);
});

// ---------- the route on the real schema ----------

let server;
let base;
let db;

async function seed(userId, tag) {
  const at = (n) => 1_700_000_000_000 + n;
  const run = (sql, params) => db.query(sql, params);
  await run("INSERT INTO hannah_users (id, email, password_hash, created_at, updated_at) VALUES ($1, $2, 'x', 0, 0)", [userId, `${userId}@example.com`]);
  await run("INSERT INTO hannah_workforce_tasks (user_id, id, title, objective, status, created_at, updated_at) VALUES ($1, $2, $3, $4, 'queued', $5, $5)", [userId, `task_${tag}_1`, `Quarterly report ${tag}`, "Collect the numbers", at(1)]);
  await run("INSERT INTO hannah_workforce_tasks (user_id, id, title, objective, status, created_at, updated_at) VALUES ($1, $2, $3, $4, 'queued', $5, $5)", [userId, `task_${tag}_pct`, "Raise coverage to 100% today", "tests", at(2)]);
  await run("INSERT INTO hannah_workforce_tasks (user_id, id, title, objective, status, created_at, updated_at) VALUES ($1, $2, $3, $4, 'queued', $5, $5)", [userId, `task_${tag}_pct2`, "Raise coverage to 1000 lines", "tests", at(3)]);
  await run("INSERT INTO hannah_workforce_tasks (user_id, id, title, objective, status, created_at, updated_at) VALUES ($1, $2, $3, $4, 'queued', $5, $5)", [userId, `task_${tag}_us`, "Rename snake_case", "code", at(4)]);
  await run("INSERT INTO hannah_workforce_tasks (user_id, id, title, objective, status, created_at, updated_at) VALUES ($1, $2, $3, $4, 'queued', $5, $5)", [userId, `task_${tag}_us2`, "Rename snakeXcase", "code", at(5)]);
  await run("INSERT INTO hannah_workforce_skills (user_id, id, name, description, status, source, created_at, updated_at) VALUES ($1, $2, $3, 'Writes the report', 'draft', 'manual', $4, $4)", [userId, `skill_${tag}`, `Report skill ${tag}`, at(6)]);
  await run("INSERT INTO hannah_workforce_skills (user_id, id, name, description, status, source, archived_at, created_at, updated_at) VALUES ($1, $2, 'Archived report skill', '', 'draft', 'manual', 1, $3, $3)", [userId, `skillold_${tag}`, at(7)]);
  await run("INSERT INTO hannah_bots (user_id, id, name, description, role, created_at, updated_at) VALUES ($1, $2, $3, 'Drafts reports', 'analyst', $4, $4)", [userId, `bot_${tag}`, `Analyst ${tag}`, at(8)]);
  await run(
    "INSERT INTO hannah_devices (user_id, id, hub_id, name, location, status, profile_source, profile, settings, key_id, wrapped_key, ciphertext, writable, always_ask, created_at, updated_at) VALUES ($1, $2, 'hub1', $3, 'Report room', 'online', 'catalog', '{}', '{}', 'kid', 'WRAPPEDKEYVALUE', 'CIPHERTEXTVALUE', '[]', '[]', $4, $4)",
    [userId, `dev_${tag}`, `Thermostat ${tag}`, at(9)],
  );
  await run("INSERT INTO hannah_workforce_memory (user_id, id, scope, kind, content, sensitive, created_at, updated_at) VALUES ($1, $2, 'user', 'fact', $3, 0, $4, $4)", [userId, `mem_${tag}`, `The report goes to finance (${tag})`, at(10)]);
  await run("INSERT INTO hannah_workforce_memory (user_id, id, scope, kind, content, sensitive, created_at, updated_at) VALUES ($1, $2, 'user', 'fact', $3, 1, $4, $4)", [userId, `memsens_${tag}`, `Private report detail ${tag}`, at(11)]);
  await run("INSERT INTO hannah_workforce_memory (user_id, id, scope, kind, content, sensitive, expires_at, created_at, updated_at) VALUES ($1, $2, 'user', 'fact', $3, 0, 5, $4, $4)", [userId, `memold_${tag}`, `Expired report note ${tag}`, at(12)]);
  await run("INSERT INTO hannah_routines (user_id, id, name, description, mode, status, created_at, updated_at) VALUES ($1, $2, $3, 'Every Monday', 'schedule', 'active', $4, $4)", [userId, `rt_${tag}`, `Weekly report ${tag}`, at(13)]);
  await run("INSERT INTO hannah_artifacts (user_id, id, name, type, storage_key, created_at, updated_at) VALUES ($1, $2, $3, 'text/markdown', 'STORAGEKEYVALUE', $4, $4)", [userId, `art_${tag}`, `report-${tag}.md`, at(14)]);
  await run("INSERT INTO hannah_workforce_secrets (user_id, id, name, kind, key_id, wrapped_key, ciphertext, created_at, updated_at) VALUES ($1, $2, 'report api key', 'api-key', 'kid', 'WRAPPEDKEYVALUE', 'SECRETCIPHER', $3, $3)", [userId, `sec_${tag}`, at(15)]);
  await run("INSERT INTO hannah_user_data (user_id, namespace, value, version, updated_at) VALUES ($1, 'projects', $2, 1, $3)", [userId, JSON.stringify([{ id: `proj_${tag}`, name: `Report project ${tag}`, instructions: "Keep it short", createdAt: 1, updatedAt: 2 }]), at(16)]);
}

test.before(async () => {
  if (pglite) await require("./db").useDatabase(await require("./db/pglite-adapter").createPgliteAdapter());
  db = await getDatabase();
  await seed("u_alice", "alice");
  await seed("u_bob", "bob");
  const app = express();
  app.use((req, res, next) => { const user = req.get("x-test-user"); if (user) res.locals.hannahAccount = { id: user, via: "session" }; next(); });
  app.use("/api", search.createSearchRouter());
  server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  base = `http://127.0.0.1:${server.address().port}`;
});
test.after(async () => { server?.close(); await require("./db").resetDatabase(); });

async function get(user, query) {
  const response = await fetch(`${base}/api/search?${new URLSearchParams(query)}`, { headers: user ? { "x-test-user": user } : {} });
  return { status: response.status, body: await response.json() };
}

test("signed out is refused", async () => {
  const response = await get(null, { q: "report" });
  assert.equal(response.status, 401);
});

test("each account sees only its own rows, of every kind", async () => {
  const alice = await get("u_alice", { q: "report", perKind: "25", limit: "100" });
  assert.equal(alice.status, 200);
  const kinds = new Set(alice.body.results.map((item) => item.kind));
  assert.deepEqual([...kinds].sort(), ["artifact", "bot", "device", "memory", "project", "routine", "skill", "task"]);
  const text = JSON.stringify(alice.body);
  assert.doesNotMatch(text, /bob/i);
  for (const item of alice.body.results) assert.match(item.id, /alice/);
  // Nothing from the secret store or the device's keys and ciphertext.
  assert.doesNotMatch(text, /SECRETCIPHER|CIPHERTEXTVALUE|WRAPPEDKEYVALUE|STORAGEKEYVALUE|sec_alice/);

  const bob = await get("u_bob", { q: "alice" });
  assert.equal(bob.status, 200);
  assert.deepEqual(bob.body.results, []);
  const bobReport = await get("u_bob", { q: "report", perKind: "25", limit: "100" });
  for (const item of bobReport.body.results) assert.match(item.id, /bob/);
});

test("sensitive and expired memory, and archived skills, are left out", async () => {
  const { body } = await get("u_alice", { q: "report", perKind: "25", limit: "100" });
  const ids = body.results.map((item) => item.id);
  assert.ok(ids.includes("mem_alice"));
  assert.ok(!ids.includes("memsens_alice"));
  assert.ok(!ids.includes("memold_alice"));
  assert.ok(ids.includes("skill_alice"));
  assert.ok(!ids.includes("skillold_alice"));
});

test("% and _ match themselves, not any text", async () => {
  const percent = await get("u_alice", { q: "100%", kinds: "task" });
  assert.deepEqual(percent.body.results.map((item) => item.id), ["task_alice_pct"]);
  const underscore = await get("u_alice", { q: "snake_case", kinds: "task" });
  assert.deepEqual(underscore.body.results.map((item) => item.id), ["task_alice_us"]);
  const backslash = await get("u_alice", { q: "\\", kinds: "task" });
  assert.deepEqual(backslash.body.results, []);
});

test("the kinds filter limits what is searched", async () => {
  const { status, body } = await get("u_alice", { q: "report", kinds: "routine,artifact" });
  assert.equal(status, 200);
  assert.deepEqual(body.kinds, ["routine", "artifact"]);
  assert.deepEqual(body.results.map((item) => item.kind).sort(), ["artifact", "routine"]);
  assert.deepEqual(Object.keys(body.groups).sort(), ["artifact", "routine"]);
  const bad = await get("u_alice", { q: "report", kinds: "secret" });
  assert.equal(bad.status, 400);
  assert.equal(bad.body.reason, "invalid");
});

test("limits apply per kind and overall, and ranking is stable", async () => {
  const perKind = await get("u_alice", { q: "raise", kinds: "task", perKind: "1" });
  assert.equal(perKind.body.results.length, 1);
  const overall = await get("u_alice", { q: "report", limit: "3" });
  assert.equal(overall.body.results.length, 3);
  const capped = await get("u_alice", { q: "e", perKind: "999", limit: "999" });
  assert.ok(capped.body.results.length <= search.MAX_LIMIT);
  const again = await get("u_alice", { q: "report", limit: "3" });
  assert.deepEqual(again.body.results, overall.body.results);
  // Title prefix beats a match elsewhere: "Report project" and "Report skill" lead.
  const first = overall.body.results.slice(0, 2).map((item) => item.kind);
  assert.deepEqual(first, ["project", "skill"]);
  for (const item of overall.body.results) {
    assert.equal(typeof item.title, "string");
    assert.equal(typeof item.snippet, "string");
    assert.equal(typeof item.target.screen, "string");
  }
});

test("matching is case-insensitive on both databases", async () => {
  const { body } = await get("u_alice", { q: "QUARTERLY", kinds: "task" });
  assert.deepEqual(body.results.map((item) => item.id), ["task_alice_1"]);
});
