"use strict";

/**
 * Your devices: every install signed in to an account.
 *
 * - Each install registers itself with PUT /account/devices/:id (its own
 *   random id, a name such as "Harsh's MacBook", its kind, platform, app
 *   version and what it can do) and repeats the same call as a light
 *   heartbeat while it's open. The row lives in the account's database, so
 *   every server instance sees the same list; nothing is kept in memory.
 * - The name is the account's: an install sends one only the first time, and
 *   reads back whatever it was renamed to from another device.
 * - The row remembers the session (as its hash) the device signed in with.
 *   "Sign out" from another device deletes exactly that session, so the
 *   device's next request is refused, and withdraws requests still waiting
 *   for it.
 * - What another device would see differently (a new device, a rename, new
 *   capabilities, a sign-out) bumps the account's change sequence for
 *   "devices" in the same transaction (account-changes.js), so the list on
 *   the person's other devices updates through GET /account/changes. A plain
 *   heartbeat doesn't: it would wake every device once a minute for nothing,
 *   and "online" is worked out from last_seen_at when the list is read.
 * - Device-specific state (hardware details, diagnostics, wake word, window
 *   layout, tokens) never comes here: only what another device needs to show
 *   the list and pick where a request goes.
 */

const express = require("express");
const { getDatabase } = require("./db");
const { recordChange } = require("./account-changes");

const DEVICE_ID_PATTERN = /^[A-Za-z0-9_-]{8,64}$/;
const KINDS = new Set(["web", "desktop", "android", "ios", "os"]);
/** What a device can do for another one. A request aimed at a capability goes to a device that registered it. */
// phone_control: the Android sideload build with its accessibility service on; mcp: the desktop app with the person's MCP servers on.
const CAPABILITIES = new Set(["computer_control", "files", "phone_call", "sms", "camera", "local_model", "robot", "browser", "phone_control", "mcp"]);
/** A device that sent a heartbeat this recently counts as online (the app sends one a minute while it's open). */
const ONLINE_MS = 150_000;
const MAX_DEVICES = 50;
/** Devices not seen for this long drop off the list; a signed-out one after a month. */
const FORGET_MS = 180 * 24 * 60 * 60_000;
const FORGET_REVOKED_MS = 30 * 24 * 60 * 60_000;

const clean = (value, max) => String(value ?? "").replace(/[\u0000-\u001f\u007f]/g, " ").replace(/\s+/g, " ").trim().slice(0, max);

function parseCapabilities(value) {
  try {
    const list = JSON.parse(value || "[]");
    return Array.isArray(list) ? list.filter((item) => CAPABILITIES.has(item)) : [];
  } catch {
    return [];
  }
}

function readCapabilities(value) {
  return Array.isArray(value) ? [...new Set(value.filter((item) => typeof item === "string" && CAPABILITIES.has(item)))].sort() : [];
}

/** A device row as the apps see it. `signedIn` is false once its session ended (signed out here, expired or signed out elsewhere). */
function publicDevice(row, now, currentSessionId = null) {
  const signedIn = Boolean(row.session_id) && row.session_live !== null && row.session_live !== undefined && Number(row.session_live) > now;
  return {
    id: row.id,
    name: row.name,
    kind: row.kind,
    platform: row.platform || "",
    appVersion: row.app_version || "",
    capabilities: parseCapabilities(row.capabilities),
    signedIn,
    online: signedIn && now - Number(row.last_seen_at) < ONLINE_MS,
    lastSeenAt: Number(row.last_seen_at),
    createdAt: Number(row.created_at),
    current: Boolean(currentSessionId) && row.session_id === currentSessionId,
  };
}

const SELECT_DEVICES = "SELECT d.*, s.expires_at AS session_live FROM hannah_account_devices d LEFT JOIN hannah_sessions s ON s.id = d.session_id AND s.user_id = d.user_id";

async function listDevices(db, userId) {
  const { rows } = await db.query(`${SELECT_DEVICES} WHERE d.user_id = $1 AND d.revoked_at IS NULL ORDER BY d.last_seen_at DESC`, [userId]);
  return rows;
}

async function loadDevice(db, userId, id) {
  return (await db.query(`${SELECT_DEVICES} WHERE d.user_id = $1 AND d.id = $2`, [userId, id])).rows[0] || null;
}

/**
 * The device a request comes from, checked: registered to this account, not
 * signed out, and registered with this very session (so one session can't act
 * as another of the account's devices). Throws with a status otherwise.
 */
async function requireOwnDevice(db, account, deviceId) {
  const id = String(deviceId || "");
  if (!DEVICE_ID_PATTERN.test(id)) throw Object.assign(new Error("deviceId must be 8–64 letters, digits, - or _."), { status: 400 });
  const row = await loadDevice(db, account.id, id);
  if (!row || row.revoked_at !== null || row.session_id !== account.sessionId) {
    throw Object.assign(new Error("Register this device with your account first."), { status: 409, reason: "device-unregistered" });
  }
  return row;
}

async function audit(db, userId, event, detail) {
  try {
    const { randomUUID } = require("node:crypto");
    await db.query("INSERT INTO hannah_audit (id, user_id, event, detail, created_at) VALUES ($1, $2, $3, $4, $5)", [randomUUID(), userId, event, JSON.stringify(detail).slice(0, 2000), Date.now()]);
  } catch (error) {
    console.error(`Audit write failed (${error?.code || error?.name || "error"}).`);
  }
}

function createAccountDevicesRouter({ now = () => Date.now() } = {}) {
  const router = express.Router();
  const withUser = (handler) => async (req, res) => {
    const account = res.locals.hannahAccount;
    if (!account || account.via !== "session") return res.status(401).json({ error: "Sign in to see your devices.", reason: "signin-required" });
    const db = await getDatabase().catch(() => null);
    if (!db) return res.status(503).json({ error: "Your devices need the account database." });
    try {
      return await handler(req, res, db, account);
    } catch (error) {
      if (!error.status) console.error(`Device request failed (${error?.code || error?.name || "error"}).`);
      return res.status(error.status || 500).json({ error: error.status ? error.message : "The device request failed.", ...(error.reason ? { reason: error.reason } : {}) });
    }
  };
  const deviceId = (req) => {
    const id = String(req.params.id || "");
    if (!DEVICE_ID_PATTERN.test(id)) throw Object.assign(new Error("Unknown device."), { status: 404 });
    return id;
  };

  router.get("/account/devices", withUser(async (_req, res, db, account) => {
    const at = now();
    const rows = await listDevices(db, account.id);
    res.json({ devices: rows.map((row) => publicDevice(row, at, account.sessionId)), serverTime: at, onlineWindowMs: ONLINE_MS });
  }));

  // Register, and the heartbeat: the same call. The name is used only when the device is new.
  router.put("/account/devices/:id", withUser(async (req, res, db, account) => {
    const id = deviceId(req);
    const kind = String(req.body?.kind || "");
    if (!KINDS.has(kind)) return res.status(400).json({ error: `kind must be one of ${[...KINDS].join(", ")}.` });
    const name = clean(req.body?.name, 60) || "My device";
    const platform = clean(req.body?.platform, 40);
    const appVersion = clean(req.body?.appVersion, 40);
    const capabilities = JSON.stringify(readCapabilities(req.body?.capabilities));
    const at = now();
    const existing = await loadDevice(db, account.id, id);
    // An id still held by another live session belongs to that device: taking
    // it over would let this session pick up requests meant for it. The same
    // install signing in again has a new session only after the old one ended.
    if (existing && existing.revoked_at === null && existing.session_id && existing.session_id !== account.sessionId && existing.session_live !== null && existing.session_live !== undefined && Number(existing.session_live) > at) {
      return res.status(409).json({ error: "Another signed-in device already uses this id.", reason: "device-id-in-use" });
    }
    if (!existing) {
      await db.query("DELETE FROM hannah_account_devices WHERE user_id = $1 AND (last_seen_at < $2 OR (revoked_at IS NOT NULL AND revoked_at < $3))", [account.id, at - FORGET_MS, at - FORGET_REVOKED_MS]);
      const { rows } = await db.query("SELECT COUNT(*) AS count FROM hannah_account_devices WHERE user_id = $1 AND revoked_at IS NULL", [account.id]);
      if (Number(rows[0]?.count) >= MAX_DEVICES) return res.status(409).json({ error: `An account can have up to ${MAX_DEVICES} devices. Remove one you no longer use first.` });
    }
    // One statement either way, so two tabs registering at once can't collide;
    // the same rule as above holds inside it, so a race can't take the id over either.
    // Bumped with "devices" only when another device would see something new.
    const visible = !existing || existing.revoked_at !== null || existing.session_id !== account.sessionId || existing.kind !== kind
      || (existing.platform || "") !== platform || (existing.app_version || "") !== appVersion || existing.capabilities !== capabilities
      || !(existing.session_live !== null && existing.session_live !== undefined && Number(existing.session_live) > at);
    const written = await db.transaction(async (query) => {
      const result = await query(
      `INSERT INTO hannah_account_devices (user_id, id, name, kind, platform, app_version, capabilities, session_id, created_at, last_seen_at) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $9)
       ON CONFLICT (user_id, id) DO UPDATE SET kind = excluded.kind, platform = excluded.platform, app_version = excluded.app_version, capabilities = excluded.capabilities, session_id = excluded.session_id, last_seen_at = excluded.last_seen_at, revoked_at = NULL
       WHERE hannah_account_devices.revoked_at IS NOT NULL OR hannah_account_devices.session_id IS NULL OR hannah_account_devices.session_id = excluded.session_id
         OR NOT EXISTS (SELECT 1 FROM hannah_sessions s WHERE s.id = hannah_account_devices.session_id AND s.user_id = hannah_account_devices.user_id AND s.expires_at > $9)`,
      [account.id, id, name, kind, platform || null, appVersion || null, capabilities, account.sessionId, at],
      );
      if (result.rowCount && visible) await recordChange(query, account.id, "devices", at);
      return result;
    });
    if (!written.rowCount) return res.status(409).json({ error: "Another signed-in device already uses this id.", reason: "device-id-in-use" });
    if (!existing || existing.revoked_at !== null) await audit(db, account.id, "device.registered", { name: existing?.name || name, kind });
    res.status(existing ? 200 : 201).json({ device: publicDevice(await loadDevice(db, account.id, id), at, account.sessionId), onlineWindowMs: ONLINE_MS });
  }));

  router.patch("/account/devices/:id", withUser(async (req, res, db, account) => {
    const id = deviceId(req);
    const name = clean(req.body?.name, 60);
    if (!name) return res.status(400).json({ error: "Give the device a name." });
    const result = await db.transaction(async (query) => {
      const renamed = await query("UPDATE hannah_account_devices SET name = $1 WHERE user_id = $2 AND id = $3 AND revoked_at IS NULL", [name, account.id, id]);
      if (renamed.rowCount) await recordChange(query, account.id, "devices", now());
      return renamed;
    });
    if (!result.rowCount) return res.status(404).json({ error: "Unknown device." });
    res.json({ device: publicDevice(await loadDevice(db, account.id, id), now(), account.sessionId) });
  }));

  // Sign a device out from any of the account's devices: its session ends at once.
  router.delete("/account/devices/:id", withUser(async (req, res, db, account) => {
    const id = deviceId(req);
    const row = await loadDevice(db, account.id, id);
    if (!row || row.revoked_at !== null) return res.status(404).json({ error: "Unknown device." });
    const at = now();
    // One transaction: the session ends, the device is marked signed out, what waited for it is withdrawn,
    // and the other devices hear of both ("devices", "deviceRequests") when it commits.
    await db.transaction(async (query) => {
      if (row.session_id) await query("DELETE FROM hannah_sessions WHERE id = $1 AND user_id = $2", [row.session_id, account.id]);
      await query("UPDATE hannah_account_devices SET revoked_at = $1, session_id = NULL WHERE user_id = $2 AND id = $3", [at, account.id, id]);
      // Nothing left waiting for a device that can no longer answer.
      await query("UPDATE hannah_device_tasks SET status = 'cancelled', updated_at = $1 WHERE user_id = $2 AND kind = 'request' AND status IN ('pending', 'running') AND (target_device_id = $3 OR claimed_by_device_id = $3)", [at, account.id, id]);
      await recordChange(query, account.id, ["devices", "deviceRequests"], at);
    });
    await audit(db, account.id, "device.signed-out", { name: row.name, from: account.sessionId === row.session_id ? "itself" : "another device" });
    const current = Boolean(row.session_id) && row.session_id === account.sessionId;
    if (current) res.setHeader("Set-Cookie", "hannah_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0");
    res.json({ ok: true, signedOut: true, current });
  }));

  return router;
}

module.exports = { createAccountDevicesRouter, listDevices, loadDevice, parseCapabilities, publicDevice, requireOwnDevice, CAPABILITIES, DEVICE_ID_PATTERN, ONLINE_MS };
