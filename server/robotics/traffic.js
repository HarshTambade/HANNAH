"use strict";

/**
 * Traffic coordination between robots on the same map.
 *
 * Before a robot drives through a stretch of its route it asks for the pieces
 * of the map it will occupy: path segments (between two nodes, in either
 * direction), nodes (an intersection, a door) and zones (an aisle, a dock).
 * Each request is for a time window. The coordinator answers one of:
 *
 *   granted   nothing another robot holds overlaps it; the robot may proceed
 *             through those pieces until the window ends;
 *   waiting   it is queued behind the robots that hold or are ahead for an
 *             overlapping piece (or, asked with wait: false, refused);
 *   ended     released by the robot, expired (held past its window), the
 *             robot went offline or was removed, it waited too long, or it
 *             yielded to break a deadlock.
 *
 * Queue order is deterministic: higher priority first (a plan's priority when
 * the request names one, 1 to 5), then the earlier request, then the robot id.
 * A waiting request is granted only when nothing granted overlaps it and no
 * request ahead of it in the queue wants an overlapping piece, so a busy
 * crossing can't starve the request at the front.
 *
 * Deadlock: robot A holds what B waits for while B holds (or is queued ahead
 * for) what A waits for. The wait-for graph is checked on every decision; in a
 * cycle the robot with the lowest rank (lowest priority, then the latest
 * request, then the highest id) yields: its grants that a robot in the cycle
 * is waiting for are ended with reason "yielded", and its own request stays
 * in the queue. A robot that yields must hold before those pieces; how it
 * does so is its own business.
 *
 * What this is not: motion. The coordinator only answers "may I enter?". It
 * sends no command to any robot, and a grant never overrides a robot's own
 * safety chain (Safety Gateway, obstacle detection, emergency stop), which
 * still decides whether it actually moves. Reservations belong to one account
 * and one map: robots in different accounts never see each other here.
 */
const crypto = require("node:crypto");

const DEFAULT_WINDOW_MS = 60_000;
const MIN_WINDOW_MS = 1_000;
const MAX_WINDOW_MS = 10 * 60_000;
const DEFAULT_WAIT_MS = 5 * 60_000;
const MAX_RESOURCES = 50;
const NAME = /^[A-Za-z0-9_.:-]{1,60}$/;
const ACTIVE = ["granted", "waiting"];

const fail = (status, message, reason, extra = {}) => Object.assign(new Error(message), { status, reason, ...extra });
const parse = (text, fallback = null) => { try { return text ? JSON.parse(text) ?? fallback : fallback; } catch { return fallback; } };

/**
 * One piece of the map as a string. A segment is the same piece in either
 * direction, so its two ends are sorted.
 *   { segment: ["A", "B"] } → "segment:A|B"   { node: "B" } → "node:B"   { zone: "dock" } → "zone:dock"
 */
function resourceKey(item) {
  if (typeof item === "string") {
    const [kind, ...rest] = item.split(":");
    const value = rest.join(":");
    if (kind === "segment") return resourceKey({ segment: value.split("|") });
    if (kind === "node" || kind === "zone") return resourceKey({ [kind]: value });
    return null;
  }
  if (!item || typeof item !== "object") return null;
  if (Array.isArray(item.segment)) {
    const ends = item.segment.map(String);
    if (ends.length !== 2 || !ends.every((end) => NAME.test(end)) || ends[0] === ends[1]) return null;
    return `segment:${[...ends].sort().join("|")}`;
  }
  for (const kind of ["node", "zone"]) if (item[kind] !== undefined) return NAME.test(String(item[kind])) ? `${kind}:${item[kind]}` : null;
  return null;
}

function normalizeResources(list) {
  if (!Array.isArray(list) || !list.length) throw fail(400, "Name the segments, nodes or zones the robot will use, e.g. [{ \"segment\": [\"A\", \"B\"] }, { \"zone\": \"dock\" }].", "bad-request");
  if (list.length > MAX_RESOURCES) throw fail(400, `At most ${MAX_RESOURCES} pieces in one request.`, "bad-request");
  const keys = [];
  for (const item of list) {
    const key = resourceKey(item);
    if (!key) throw fail(400, `“${JSON.stringify(item).slice(0, 60)}” isn't a segment, node or zone (names are letters, digits and _ . : -).`, "bad-request");
    if (!keys.includes(key)) keys.push(key);
  }
  return keys.sort();
}

/** Queue order: higher priority, earlier request, robot id, request id. Negative when a goes first. */
function compareRank(a, b) {
  return (b.priority - a.priority) || (a.requestedAt - b.requestedAt) || String(a.robotId).localeCompare(String(b.robotId)) || String(a.id).localeCompare(String(b.id));
}
const overlap = (a, b) => a.resources.filter((key) => b.resources.includes(key));

/**
 * Decide everything for one map at `now`. Pure: takes the entries and which
 * robots are online, returns the entries as they should be and what changed.
 *   entries   [{ id, robotId, resources, priority, status, requestedAt, grantedAt, expiresAt, windowMs, waitUntil, reason }]
 *   absent    (robotId) → null while the robot is online on this map, else why not
 *             ("robot-offline", "robot-left-map", "robot-removed")
 */
function settle(entries, { now, absent }) {
  const list = entries.map((entry) => ({ ...entry, resources: [...entry.resources] }));
  const changes = [];
  const end = (entry, reason, extra = {}) => {
    changes.push({ id: entry.id, robotId: entry.robotId, from: entry.status, to: "ended", reason, ...extra });
    Object.assign(entry, { status: "ended", reason, endedAt: now, ...extra });
  };
  for (const entry of list) {
    if (!ACTIVE.includes(entry.status)) continue;
    const gone = absent(entry.robotId);
    if (gone) end(entry, gone);
    else if (entry.status === "granted" && entry.expiresAt <= now) end(entry, "window-expired");
    else if (entry.status === "waiting" && entry.waitUntil <= now) end(entry, "wait-timed-out");
  }
  const granted = () => list.filter((entry) => entry.status === "granted");
  const waiting = () => list.filter((entry) => entry.status === "waiting").sort(compareRank);

  function grantPass() {
    const ahead = []; // waiting requests already passed over in this pass
    for (const entry of waiting()) {
      const blockers = granted().filter((other) => other.robotId !== entry.robotId && overlap(entry, other).length);
      const queuedAhead = ahead.filter((other) => other.robotId !== entry.robotId && overlap(entry, other).length);
      if (!blockers.length && !queuedAhead.length) {
        changes.push({ id: entry.id, robotId: entry.robotId, from: "waiting", to: "granted" });
        Object.assign(entry, { status: "granted", grantedAt: now, expiresAt: now + entry.windowMs, reason: null });
      } else ahead.push(entry);
    }
  }

  /** Robot → the robots it waits for, with the request that waits. */
  function waitsFor() {
    const edges = new Map();
    const queue = waiting();
    queue.forEach((entry, index) => {
      const targets = new Set();
      for (const other of granted()) if (other.robotId !== entry.robotId && overlap(entry, other).length) targets.add(other.robotId);
      for (const other of queue.slice(0, index)) if (other.robotId !== entry.robotId && overlap(entry, other).length) targets.add(other.robotId);
      if (!edges.has(entry.robotId)) edges.set(entry.robotId, new Set());
      for (const target of targets) edges.get(entry.robotId).add(target);
    });
    return edges;
  }

  /** The first cycle in the wait-for graph (robot ids, in a fixed order), or null. */
  function findCycle() {
    const edges = waitsFor();
    const state = new Map();
    const stack = [];
    const visit = (robot) => {
      state.set(robot, "open");
      stack.push(robot);
      for (const next of [...(edges.get(robot) || [])].sort()) {
        if (state.get(next) === "open") return stack.slice(stack.indexOf(next));
        if (!state.has(next)) { const found = visit(next); if (found) return found; }
      }
      stack.pop();
      state.set(robot, "done");
      return null;
    };
    for (const robot of [...edges.keys()].sort()) {
      if (state.has(robot)) continue;
      const found = visit(robot);
      if (found) return found;
    }
    return null;
  }

  const deadlocks = [];
  grantPass();
  for (let round = 0; round < 50; round += 1) {
    const cycle = findCycle();
    if (!cycle) break;
    // Each robot in the cycle has one waiting request; the lowest ranked of those yields.
    const requests = cycle.map((robot) => waiting().find((entry) => entry.robotId === robot)).filter(Boolean);
    const victim = [...requests].sort(compareRank).pop();
    const wanted = requests.filter((entry) => entry.robotId !== victim.robotId);
    const yielded = granted().filter((entry) => entry.robotId === victim.robotId && wanted.some((other) => overlap(other, entry).length));
    if (!yielded.length) break; // cannot happen: someone in the cycle waits on what the victim holds
    for (const entry of yielded) end(entry, "yielded", { yieldedTo: wanted.filter((other) => overlap(other, entry).length).map((other) => other.robotId) });
    deadlocks.push({ robots: cycle, yielded: victim.robotId, released: yielded.map((entry) => entry.id) });
    grantPass();
  }
  return { entries: list, changes, deadlocks };
}

/** Why a waiting request waits: who holds what it needs, and who is ahead of it. */
function blockersOf(entry, entries) {
  const others = entries.filter((other) => other.id !== entry.id && other.robotId !== entry.robotId && ACTIVE.includes(other.status));
  const holding = others.filter((other) => other.status === "granted" && overlap(entry, other).length).map((other) => ({ robotId: other.robotId, reservationId: other.id, pieces: overlap(entry, other), until: other.expiresAt }));
  const queue = others.filter((other) => other.status === "waiting" && compareRank(other, entry) < 0 && overlap(entry, other).length).map((other) => ({ robotId: other.robotId, reservationId: other.id, pieces: overlap(entry, other), priority: other.priority }));
  return { holding, ahead: queue };
}

// ---------- the account's store ----------
function createTrafficCoordinator({ robotics, now = () => Date.now(), log = () => {} } = {}) {
  const rowToEntry = (row) => ({
    id: row.id, robotId: row.robot_id, map: row.map, resources: parse(row.resources, []), priority: Number(row.priority), planId: row.plan_id || null,
    status: row.status, reason: row.reason || null, requestedAt: Number(row.requested_at), grantedAt: row.granted_at === null || row.granted_at === undefined ? null : Number(row.granted_at),
    expiresAt: row.expires_at === null || row.expires_at === undefined ? null : Number(row.expires_at), windowMs: Number(row.window_ms), waitUntil: Number(row.wait_until),
    endedAt: row.ended_at === null || row.ended_at === undefined ? null : Number(row.ended_at),
  });
  const view = (entry, entries = []) => ({
    id: entry.id, robotId: entry.robotId, map: entry.map, resources: entry.resources, priority: entry.priority, planId: entry.planId, status: entry.status,
    reason: entry.reason, requestedAt: entry.requestedAt, grantedAt: entry.grantedAt, expiresAt: entry.status === "granted" ? entry.expiresAt : null, endedAt: entry.endedAt || null,
    ...(entry.yieldedTo ? { yieldedTo: entry.yieldedTo } : {}),
    ...(entry.status === "waiting" ? { waitingFor: blockersOf(entry, entries), waitUntil: entry.waitUntil } : {}),
  });
  const lockKey = (userId, map) => crypto.createHash("sha256").update(`traffic|${userId}|${map}`).digest().readUIntBE(0, 6);

  /** Which of the account's robots are online now. */
  async function onlineRobots(db, userId) {
    const robots = await robotics.listRobots(db, userId);
    return new Map(robots.map((robot) => [robot.id, robot]));
  }

  /**
   * Load the map's active entries, settle them (plus `extra`, a new request),
   * write back what changed. Runs in a transaction holding a per-map lock so
   * two decisions on one map never interleave.
   */
  async function decide(db, userId, map, { extra = null, robots = null, release = null } = {}) {
    const known = robots || await onlineRobots(db, userId);
    return db.transaction(async (query, { lock }) => {
      await lock(lockKey(userId, map));
      const at = now();
      const rows = (await query("SELECT * FROM hannah_robot_traffic WHERE user_id = $1 AND map = $2 AND status IN ('granted', 'waiting')", [userId, map])).rows;
      let entries = rows.map(rowToEntry);
      const before = new Map(entries.map((entry) => [entry.id, JSON.stringify(entry)]));
      const released = [];
      if (release) {
        for (const entry of entries) if (release(entry)) { Object.assign(entry, { status: "ended", reason: "released", endedAt: at }); released.push(entry.id); }
      }
      const absent = (robotId) => {
        const robot = known.get(robotId);
        if (!robot) return "robot-removed";
        if (robot.status !== "enrolled" || !robot.online) return "robot-offline";
        return robot.mapName === map ? null : "robot-left-map";
      };
      let result = settle(extra ? [...entries, extra] : entries, { now: at, absent });
      let refused = null;
      if (extra && extra.noWait) {
        const mine = result.entries.find((entry) => entry.id === extra.id);
        if (mine.status !== "granted") {
          // Asked not to wait: nothing is queued and nobody yields for it.
          refused = { ...view(mine, result.entries), status: "refused", reason: "conflict", waitingFor: blockersOf({ ...mine, status: "waiting" }, result.entries) };
          result = settle(entries, { now: at, absent });
        }
      }
      entries = result.entries;
      for (const entry of entries) {
        if (extra && entry.id === extra.id && !refused) {
          await query(`INSERT INTO hannah_robot_traffic (user_id, id, robot_id, map, resources, priority, plan_id, status, reason, requested_at, granted_at, expires_at, window_ms, wait_until, ended_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15)`,
          [userId, entry.id, entry.robotId, map, JSON.stringify(entry.resources), entry.priority, entry.planId || null, entry.status, entry.reason || null, entry.requestedAt, entry.grantedAt ?? null, entry.expiresAt ?? null, entry.windowMs, entry.waitUntil, entry.endedAt ?? null]);
          continue;
        }
        if (!before.has(entry.id) || before.get(entry.id) === JSON.stringify(entry)) continue;
        await query("UPDATE hannah_robot_traffic SET status = $1, reason = $2, granted_at = $3, expires_at = $4, ended_at = $5 WHERE user_id = $6 AND id = $7",
          [entry.status, entry.reason || null, entry.grantedAt ?? null, entry.expiresAt ?? null, entry.endedAt ?? null, userId, entry.id]);
      }
      for (const change of result.changes) log(`traffic ${map}: ${change.robotId} ${change.from} → ${change.to}${change.reason ? ` (${change.reason})` : ""}`);
      return { entries, changes: result.changes, deadlocks: result.deadlocks, refused, released };
    });
  }

  async function robotOnMap(db, userId, robotId) {
    const robot = await robotics.getRobot(db, userId, String(robotId || "")); // 404 when it isn't this account's
    if (robot.status !== "enrolled") throw fail(409, `${robot.name} isn't enrolled.`, "not-enrolled");
    if (!robot.online) throw fail(409, `${robot.name} is offline. A robot that isn't reporting can't hold a reservation.`, "offline");
    if (!robot.mapName) throw fail(409, `${robot.name} didn't say which map it uses, so its route can't be coordinated with others.`, "no-map");
    return robot;
  }

  /**
   * Ask for pieces of the map for a time window.
   *   { robotId, resources, windowMs?, priority? (1–5), planId?, wait? (default true), waitMs? }
   */
  async function reserve(db, userId, input = {}) {
    const robot = await robotOnMap(db, userId, input.robotId);
    const resources = normalizeResources(input.resources);
    const windowMs = input.windowMs === undefined ? DEFAULT_WINDOW_MS : Math.round(Number(input.windowMs));
    if (!Number.isFinite(windowMs) || windowMs < MIN_WINDOW_MS || windowMs > MAX_WINDOW_MS) throw fail(400, `The window is ${MIN_WINDOW_MS / 1000} s to ${MAX_WINDOW_MS / 60_000} min.`, "bad-request");
    const waitMs = input.waitMs === undefined ? DEFAULT_WAIT_MS : Math.round(Number(input.waitMs));
    if (!Number.isFinite(waitMs) || waitMs < 0 || waitMs > 60 * 60_000) throw fail(400, "waitMs is 0 to 60 minutes.", "bad-request");
    let priority = 3;
    let planId = null;
    if (input.planId) {
      const plan = await robotics.getPlan(db, userId, String(input.planId));
      if (plan.robotId !== robot.id) throw fail(400, "That plan belongs to another robot.", "bad-request");
      priority = plan.priority;
      planId = plan.id;
    } else if (input.priority !== undefined) {
      priority = Number(input.priority);
      if (!Number.isInteger(priority) || priority < 1 || priority > 5) throw fail(400, "Priority is 1 (lowest) to 5 (highest).", "bad-request");
    }
    const at = now();
    // One open request per robot: a new one replaces the robot's earlier waiting request.
    await db.query("UPDATE hannah_robot_traffic SET status = 'ended', reason = 'replaced', ended_at = $1 WHERE user_id = $2 AND robot_id = $3 AND status = 'waiting'", [at, userId, robot.id]);
    const entry = { id: `trf_${crypto.randomBytes(9).toString("hex")}`, robotId: robot.id, map: robot.mapName, resources, priority, planId, status: "waiting", reason: null, requestedAt: at, grantedAt: null, expiresAt: null, windowMs, waitUntil: at + waitMs, endedAt: null, noWait: input.wait === false };
    const result = await decide(db, userId, robot.mapName, { extra: entry });
    if (result.refused) return { status: "refused", reservation: result.refused, deadlocks: [] };
    const mine = result.entries.find((item) => item.id === entry.id);
    return { status: mine.status === "ended" ? "ended" : mine.status, reservation: view({ ...mine, map: robot.mapName }, result.entries), deadlocks: result.deadlocks };
  }

  async function entryRow(db, userId, id) {
    const row = (await db.query("SELECT * FROM hannah_robot_traffic WHERE user_id = $1 AND id = $2", [userId, String(id || "")])).rows[0];
    if (!row) throw fail(404, "No reservation with that id in your account.", "not-found");
    return rowToEntry(row);
  }

  /** The reservation as it stands now (expiry, offline robots and the queue are settled first). A robot polls this before entering. */
  async function get(db, userId, id) {
    const entry = await entryRow(db, userId, id);
    if (!ACTIVE.includes(entry.status)) return { reservation: view(entry) };
    const result = await decide(db, userId, entry.map);
    const current = result.entries.find((item) => item.id === entry.id) || await entryRow(db, userId, id);
    return { reservation: view({ ...current, map: entry.map }, result.entries), deadlocks: result.deadlocks };
  }

  /** Give back one reservation, or every reservation a robot holds or waits for. The queue moves on at once. */
  async function release(db, userId, { reservationId = null, robotId = null } = {}) {
    let map;
    let match;
    if (reservationId) {
      const entry = await entryRow(db, userId, reservationId);
      map = entry.map;
      match = (item) => item.id === entry.id;
    } else {
      const robot = await robotics.getRobot(db, userId, String(robotId || ""));
      const maps = (await db.query("SELECT DISTINCT map FROM hannah_robot_traffic WHERE user_id = $1 AND robot_id = $2 AND status IN ('granted', 'waiting')", [userId, robot.id])).rows.map((row) => row.map);
      let released = [];
      const granted = [];
      for (const each of maps) {
        const result = await decide(db, userId, each, { release: (item) => item.robotId === robot.id });
        released = released.concat(result.released);
        granted.push(...result.changes.filter((change) => change.to === "granted"));
      }
      return { released, granted };
    }
    const result = await decide(db, userId, map, { release: match });
    return { released: result.released, granted: result.changes.filter((change) => change.to === "granted") };
  }

  /** Settle every map the account has reservations on: windows that ended, robots that went offline, deadlocks. */
  async function sweep(db, userId) {
    const maps = (await db.query("SELECT DISTINCT map FROM hannah_robot_traffic WHERE user_id = $1 AND status IN ('granted', 'waiting')", [userId])).rows.map((row) => row.map);
    const robots = await onlineRobots(db, userId);
    const out = { changes: [], deadlocks: [] };
    for (const map of maps) {
      const result = await decide(db, userId, map, { robots });
      out.changes.push(...result.changes.map((change) => ({ ...change, map })));
      out.deadlocks.push(...result.deadlocks.map((item) => ({ ...item, map })));
    }
    return out;
  }

  /** Every active reservation in the account (settled first), and the most recent ended ones. */
  async function list(db, userId, { map = null, recent = 20 } = {}) {
    await sweep(db, userId);
    const params = [userId];
    let where = "user_id = $1";
    if (map) { params.push(String(map)); where += ` AND map = $${params.length}`; }
    const active = (await db.query(`SELECT * FROM hannah_robot_traffic WHERE ${where} AND status IN ('granted', 'waiting') ORDER BY requested_at`, params)).rows.map(rowToEntry);
    params.push(Math.max(0, Math.min(200, Number(recent) || 0)));
    const ended = (await db.query(`SELECT * FROM hannah_robot_traffic WHERE ${where} AND status = 'ended' ORDER BY ended_at DESC LIMIT $${params.length}`, params)).rows.map(rowToEntry);
    const maps = {};
    for (const entry of active) {
      maps[entry.map] = maps[entry.map] || { map: entry.map, granted: [], queue: [] };
      const same = active.filter((item) => item.map === entry.map);
      if (entry.status === "granted") maps[entry.map].granted.push(view(entry, same));
      else maps[entry.map].queue.push(view(entry, same));
    }
    for (const value of Object.values(maps)) value.queue.sort(compareRank);
    return { maps: Object.values(maps), ended: ended.map((entry) => view(entry)), note: "A grant is permission to enter, not a command to move. Each robot's own safety chain still decides whether it moves." };
  }

  return { get, list, release, reserve, sweep };
}

module.exports = { DEFAULT_WINDOW_MS, MAX_WINDOW_MS, blockersOf, compareRank, createTrafficCoordinator, normalizeResources, resourceKey, settle };
