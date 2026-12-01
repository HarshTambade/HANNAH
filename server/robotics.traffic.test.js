"use strict";

// Traffic coordination between robots on one map (robotics/traffic.js): the
// pure decision, then the account store on the real schema with a stand-in
// robot registry, then the HTTP routes with their ownership checks. Nothing
// here moves a robot: the coordinator only grants permission to enter.
const assert = require("node:assert/strict");
const { once } = require("node:events");
const test = require("node:test");

process.env.NODE_ENV = "test";
process.env.DATABASE_URL = process.env.HANNAH_TEST_DB === "pglite" ? "postgres://pglite.local/hannah" : "sqlite::memory:";

const express = require("express");
const { getDatabase } = require("./db");
const { createRobotAccountRouter } = require("./robotics/router");
const traffic = require("./robotics/traffic");

const fail404 = () => Object.assign(new Error("That robot isn't in your account."), { status: 404, reason: "not-found" });

/** A stand-in registry: robots per account, each online on a map unless the test says otherwise. */
function registry() {
  const robots = {
    u_asha: { r1: { id: "r1", name: "Rover 1", status: "enrolled", online: true, mapName: "warehouse" }, r2: { id: "r2", name: "Rover 2", status: "enrolled", online: true, mapName: "warehouse" }, r3: { id: "r3", name: "Rover 3", status: "enrolled", online: true, mapName: "warehouse" } },
    u_bo: { b1: { id: "b1", name: "Bo's rover", status: "enrolled", online: true, mapName: "warehouse" } },
  };
  const plans = { u_asha: { p_urgent: { id: "p_urgent", robotId: "r2", priority: 5 } } };
  return {
    robots,
    listRobots: async (_db, userId) => Object.values(robots[userId] || {}).map((robot) => ({ ...robot })),
    getRobot: async (_db, userId, id) => { const robot = robots[userId]?.[id]; if (!robot) throw fail404(); return { ...robot }; },
    getPlan: async (_db, userId, id) => { const plan = plans[userId]?.[id]; if (!plan) throw Object.assign(new Error("No such plan."), { status: 404 }); return plan; },
  };
}

// ---------- the pure decision ----------
const entry = (id, robotId, resources, extra = {}) => ({ id, robotId, resources: traffic.normalizeResources(resources), priority: 3, status: "waiting", requestedAt: 0, grantedAt: null, expiresAt: null, windowMs: 10_000, waitUntil: 1e12, ...extra });
const present = () => null;

test("a segment is the same piece in either direction; bad names are refused", () => {
  assert.equal(traffic.resourceKey({ segment: ["B", "A"] }), "segment:A|B");
  assert.equal(traffic.resourceKey("segment:B|A"), "segment:A|B");
  assert.equal(traffic.resourceKey({ zone: "dock" }), "zone:dock");
  assert.equal(traffic.resourceKey({ segment: ["A", "A"] }), null);
  assert.equal(traffic.resourceKey({ zone: "a b" }), null);
  assert.throws(() => traffic.normalizeResources([]), /Name the segments/);
});

test("two robots crossing at an intersection: the first is granted, the second waits until it is released", () => {
  const r1 = entry("a", "r1", [{ segment: ["W", "X"] }, { node: "X" }, { segment: ["X", "E"] }], { requestedAt: 1 });
  const r2 = entry("b", "r2", [{ segment: ["N", "X"] }, { node: "X" }, { segment: ["X", "S"] }], { requestedAt: 2 });
  let out = traffic.settle([r1, r2], { now: 100, absent: present });
  assert.equal(out.entries.find((item) => item.id === "a").status, "granted");
  assert.equal(out.entries.find((item) => item.id === "b").status, "waiting");
  assert.deepEqual(traffic.blockersOf(out.entries[1], out.entries).holding.map((item) => item.pieces), [["node:X"]]);
  // Opposite directions on one segment conflict too.
  const head = traffic.settle([entry("c", "r1", [{ segment: ["A", "B"] }], { requestedAt: 1 }), entry("d", "r2", [{ segment: ["B", "A"] }], { requestedAt: 2 })], { now: 100, absent: present });
  assert.deepEqual(head.entries.map((item) => item.status), ["granted", "waiting"]);
  // r1 is through: the crossing passes to r2.
  out.entries[0].status = "ended";
  out = traffic.settle(out.entries, { now: 200, absent: present });
  const second = out.entries.find((item) => item.id === "b");
  assert.equal(second.status, "granted");
  assert.equal(second.expiresAt, 200 + 10_000);
});

test("the queue is ordered by priority, then the earlier request; nobody behind jumps the front", () => {
  const holder = entry("h", "r1", [{ zone: "dock" }], { status: "granted", grantedAt: 0, expiresAt: 1000 });
  const early = entry("e", "r2", [{ zone: "dock" }], { requestedAt: 5 });
  const urgent = entry("u", "r3", [{ zone: "dock" }, { zone: "aisle" }], { requestedAt: 9, priority: 5 });
  const sneaky = entry("s", "r4", [{ zone: "aisle" }], { requestedAt: 10 });
  let out = traffic.settle([holder, early, urgent, sneaky], { now: 10, absent: present });
  assert.deepEqual(out.entries.map((item) => item.status), ["granted", "waiting", "waiting", "waiting"], "the aisle is free, but the urgent request ahead wants it");
  out = traffic.settle(out.entries, { now: 1000, absent: present });
  assert.deepEqual(out.changes.map((change) => [change.id, change.to, change.reason || ""]), [["h", "ended", "window-expired"], ["u", "granted", ""]]);
  assert.equal(out.entries.find((item) => item.id === "e").status, "waiting");
});

test("a reservation held past its window, or by a robot that went offline, is released", () => {
  const late = entry("l", "r1", [{ zone: "dock" }], { status: "granted", grantedAt: 0, expiresAt: 50 });
  const gone = entry("g", "r2", [{ zone: "aisle" }], { status: "granted", grantedAt: 0, expiresAt: 1e9 });
  const out = traffic.settle([late, gone], { now: 60, absent: (robot) => (robot === "r2" ? "robot-offline" : null) });
  assert.deepEqual(out.entries.map((item) => [item.status, item.reason]), [["ended", "window-expired"], ["ended", "robot-offline"]]);
});

test("a deadlock between two waiting robots is found and the lower-ranked one yields", () => {
  // r1 holds A-B and wants B-C; r2 holds B-C and wants A-B.
  const r1Holds = entry("h1", "r1", [{ segment: ["A", "B"] }], { status: "granted", grantedAt: 0, expiresAt: 1e9, requestedAt: 1 });
  const r2Holds = entry("h2", "r2", [{ segment: ["B", "C"] }], { status: "granted", grantedAt: 0, expiresAt: 1e9, requestedAt: 2 });
  const r1Wants = entry("w1", "r1", [{ segment: ["B", "C"] }], { requestedAt: 10 });
  const r2Wants = entry("w2", "r2", [{ segment: ["A", "B"] }], { requestedAt: 11 });
  const out = traffic.settle([r1Holds, r2Holds, r1Wants, r2Wants], { now: 20, absent: present });
  assert.equal(out.deadlocks.length, 1);
  assert.deepEqual(out.deadlocks[0].robots.sort(), ["r1", "r2"]);
  assert.equal(out.deadlocks[0].yielded, "r2", "equal priority: the later request yields");
  const by = Object.fromEntries(out.entries.map((item) => [item.id, item]));
  assert.equal(by.h2.status, "ended");
  assert.equal(by.h2.reason, "yielded");
  assert.deepEqual(by.h2.yieldedTo, ["r1"]);
  assert.equal(by.w1.status, "granted", "r1 gets what r2 gave up");
  assert.equal(by.w2.status, "waiting", "r2 still waits, behind r1");
  assert.equal(by.h1.status, "granted");
  // With r2 on an urgent plan, r1 yields instead.
  const swapped = traffic.settle([r1Holds, r2Holds, r1Wants, { ...r2Wants, priority: 5 }], { now: 20, absent: present });
  assert.equal(swapped.deadlocks[0].yielded, "r1");
  // The decision is the same however the entries are ordered.
  const reordered = traffic.settle([r2Wants, r1Wants, r2Holds, r1Holds], { now: 20, absent: present });
  assert.deepEqual(reordered.deadlocks, out.deadlocks);
});

test("a three-robot cycle through the queue is broken too", () => {
  const holds = [entry("h1", "r1", [{ zone: "z1" }], { status: "granted", grantedAt: 0, expiresAt: 1e9 }), entry("h2", "r2", [{ zone: "z2" }], { status: "granted", grantedAt: 0, expiresAt: 1e9 }), entry("h3", "r3", [{ zone: "z3" }], { status: "granted", grantedAt: 0, expiresAt: 1e9 })];
  const wants = [entry("w1", "r1", [{ zone: "z2" }], { requestedAt: 1 }), entry("w2", "r2", [{ zone: "z3" }], { requestedAt: 2 }), entry("w3", "r3", [{ zone: "z1" }], { requestedAt: 3 })];
  const out = traffic.settle([...holds, ...wants], { now: 5, absent: present });
  assert.equal(out.deadlocks.length, 1);
  assert.equal(out.deadlocks[0].yielded, "r3");
  assert.equal(out.entries.find((item) => item.id === "w2").status, "granted");
});

// ---------- the account store and the routes ----------
let db;
let reg;
let clock = 1_000_000;
let coordinator;
let server;
let base;
const call = async (user, method, route, body) => {
  const response = await fetch(`${base}/api${route}`, { method, headers: { "x-test-user": user || "", ...(body ? { "Content-Type": "application/json" } : {}) }, ...(body ? { body: JSON.stringify(body) } : {}) });
  return { status: response.status, body: await response.json() };
};

test.before(async () => {
  if (process.env.HANNAH_TEST_DB === "pglite") await require("./db").useDatabase(await require("./db/pglite-adapter").createPgliteAdapter());
  db = await getDatabase();
  for (const id of ["u_asha", "u_bo"]) await db.query("INSERT INTO hannah_users (id, email, password_hash, created_at, updated_at) VALUES ($1, $2, 'x', 0, 0)", [id, `${id}@example.com`]);
  reg = registry();
  coordinator = traffic.createTrafficCoordinator({ robotics: reg, now: () => clock });
  const app = express();
  app.use((req, res, next) => { const user = req.get("x-test-user"); if (user) res.locals.hannahAccount = { id: user, via: "api-key" }; next(); });
  app.use("/api", createRobotAccountRouter({ robotics: reg, engine: null, traffic: coordinator }));
  server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  base = `http://127.0.0.1:${server.address().port}`;
});
test.after(async () => { server?.close(); await require("./db").resetDatabase(); });

test("over HTTP: crossing robots queue, release moves the queue, a window that ends frees the piece", async () => {
  const crossing = (robotId, from, to) => ({ robotId, resources: [{ segment: [from, "X"] }, { node: "X" }, { segment: ["X", to] }], windowMs: 30_000 });
  const first = await call("u_asha", "POST", "/robots/traffic/reservations", crossing("r1", "W", "E"));
  assert.equal(first.status, 201, JSON.stringify(first.body));
  assert.equal(first.body.status, "granted");
  clock += 10;
  const second = await call("u_asha", "POST", "/robots/traffic/reservations", crossing("r2", "N", "S"));
  assert.equal(second.status, 202);
  assert.equal(second.body.status, "waiting");
  assert.equal(second.body.reservation.waitingFor.holding[0].robotId, "r1");
  // Asked not to wait: refused, nothing queued.
  const impatient = await call("u_asha", "POST", "/robots/traffic/reservations", { ...crossing("r3", "S", "N"), wait: false });
  assert.equal(impatient.status, 409);
  assert.equal(impatient.body.status, "refused");
  let board = await call("u_asha", "GET", "/robots/traffic");
  assert.equal(board.body.maps[0].granted.length, 1);
  assert.deepEqual(board.body.maps[0].queue.map((item) => item.robotId), ["r2"]);
  // r1 is through and releases: r2 is granted at once.
  const released = await call("u_asha", "POST", `/robots/traffic/reservations/${first.body.reservation.id}/release`);
  assert.deepEqual(released.body.released, [first.body.reservation.id]);
  assert.equal(released.body.granted[0].robotId, "r2");
  let polled = await call("u_asha", "GET", `/robots/traffic/reservations/${second.body.reservation.id}`);
  assert.equal(polled.body.reservation.status, "granted");
  // r2 never releases: past its window the reservation ends by itself.
  clock += 30_001;
  polled = await call("u_asha", "GET", `/robots/traffic/reservations/${second.body.reservation.id}`);
  assert.equal(polled.body.reservation.status, "ended");
  assert.equal(polled.body.reservation.reason, "window-expired");
});

test("over HTTP: a robot that goes offline loses its reservation and the waiting robot gets it", async () => {
  const held = await call("u_asha", "POST", "/robots/traffic/reservations", { robotId: "r1", resources: [{ zone: "dock" }] });
  assert.equal(held.body.status, "granted");
  const waiting = await call("u_asha", "POST", "/robots/traffic/reservations", { robotId: "r2", resources: [{ zone: "dock" }] });
  assert.equal(waiting.body.status, "waiting");
  reg.robots.u_asha.r1.online = false;
  const polled = await call("u_asha", "GET", `/robots/traffic/reservations/${waiting.body.reservation.id}`);
  assert.equal(polled.body.reservation.status, "granted");
  const lost = await call("u_asha", "GET", `/robots/traffic/reservations/${held.body.reservation.id}`);
  assert.equal(lost.body.reservation.reason, "robot-offline");
  // An offline robot can't ask.
  const refused = await call("u_asha", "POST", "/robots/traffic/reservations", { robotId: "r1", resources: [{ zone: "aisle" }] });
  assert.equal(refused.status, 409);
  assert.equal(refused.body.reason, "offline");
  reg.robots.u_asha.r1.online = true;
  await call("u_asha", "POST", "/robots/r2/traffic/release");
});

test("over HTTP: a deadlock is broken by the plan priority, and the yield is reported", async () => {
  const take = async (robotId, resources, extra = {}) => (await call("u_asha", "POST", "/robots/traffic/reservations", { robotId, resources, ...extra })).body;
  assert.equal((await take("r1", [{ segment: ["A", "B"] }])).status, "granted");
  clock += 1;
  assert.equal((await take("r2", [{ segment: ["B", "C"] }])).status, "granted");
  clock += 1;
  const r1Wants = await take("r1", [{ segment: ["B", "C"] }]);
  assert.equal(r1Wants.status, "waiting");
  clock += 1;
  // r2 asks under an urgent plan (priority 5): r1 is lower and yields A-B.
  const r2Wants = await take("r2", [{ segment: ["A", "B"] }], { planId: "p_urgent" });
  assert.equal(r2Wants.status, "granted");
  assert.equal(r2Wants.deadlocks.length, 1);
  assert.equal(r2Wants.deadlocks[0].yielded, "r1");
  const board = await call("u_asha", "GET", "/robots/traffic?recent=5");
  assert.ok(board.body.ended.some((item) => item.robotId === "r1" && item.reason === "yielded"));
  assert.deepEqual(board.body.maps[0].queue.map((item) => item.robotId), ["r1"], "r1's own request is still queued");
  for (const robot of ["r1", "r2"]) await call("u_asha", "POST", `/robots/${robot}/traffic/release`);
});

test("over HTTP: accounts are isolated — no reserving, reading or releasing another account's robots, and no conflicts across accounts", async () => {
  const mine = await call("u_asha", "POST", "/robots/traffic/reservations", { robotId: "r1", resources: [{ zone: "dock" }] });
  assert.equal(mine.body.status, "granted");
  // Bo's robot on a map of the same name, same zone: a different site, no conflict.
  const bos = await call("u_bo", "POST", "/robots/traffic/reservations", { robotId: "b1", resources: [{ zone: "dock" }] });
  assert.equal(bos.body.status, "granted");
  // Bo can't use Asha's robot, see her reservation, or release it.
  assert.equal((await call("u_bo", "POST", "/robots/traffic/reservations", { robotId: "r2", resources: [{ zone: "aisle" }] })).status, 404);
  assert.equal((await call("u_bo", "GET", `/robots/traffic/reservations/${mine.body.reservation.id}`)).status, 404);
  assert.equal((await call("u_bo", "POST", `/robots/traffic/reservations/${mine.body.reservation.id}/release`)).status, 404);
  assert.equal((await call("u_bo", "POST", "/robots/r1/traffic/release")).status, 404);
  const board = await call("u_bo", "GET", "/robots/traffic");
  assert.deepEqual(board.body.maps.flatMap((map) => map.granted.map((item) => item.robotId)), ["b1"]);
  // Signed out: nothing.
  assert.equal((await call("", "GET", "/robots/traffic")).status, 401);
  const still = await call("u_asha", "GET", `/robots/traffic/reservations/${mine.body.reservation.id}`);
  assert.equal(still.body.reservation.status, "granted");
});
