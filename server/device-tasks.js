"use strict";

/**
 * Tasks across devices.
 *
 * A signed-in user's devices report what they're working on (agent team runs,
 * automations) and ask for approvals here, so the user can follow a task
 * started on the laptop and approve or deny its next action from the phone.
 *
 * - The device that runs a task owns it: it creates and updates the row. The
 *   work itself never runs on the server.
 * - Approvals are rows of kind "approval" with status "waiting". Any of the
 *   user's signed-in devices can decide one, once: the decision is a single
 *   conditional UPDATE, so two devices answering at the same time can't both
 *   win, and an expired request can't be approved.
 * - Rows are visible only to the account that created them, and old rows are
 *   pruned after a week.
 * - Every write bumps the account's change sequence for "deviceTasks"
 *   (account-changes.js), so the user's other devices hear of a new approval
 *   or a finished task within seconds instead of at their next poll.
 * - Requests between devices are rows of kind "request": a chat handed off to
 *   another device, a link or a note sent to it, or something one device asks
 *   another to do because it can't ("call Mum" from the laptop goes to the
 *   phone). A request is aimed at one device or at any device with a
 *   capability (account-devices.js). The receiving device shows it to the
 *   person; picking it up is one conditional UPDATE, so only one device takes
 *   it, and only before it expires. The work runs on that device through its
 *   own tools and approvals, never here; it reports the outcome back.
 * - Request writes bump "deviceRequests" in the same transaction as the write,
 *   so the receiving device hears of a request (and the sender of its outcome)
 *   through GET /account/changes within seconds, without polling.
 */

const express = require("express");
const { randomUUID } = require("node:crypto");
const { getDatabase } = require("./db");
const { emitUserEvent } = require("./webhooks");
const { noteChange, recordChange } = require("./account-changes");
const { CAPABILITIES, listDevices, parseCapabilities, publicDevice, requireOwnDevice } = require("./account-devices");

const TASK_STATUSES = new Set(["running", "done", "failed", "stopped", "needs-attention"]);
const APPROVAL_FINAL = new Set(["approved", "denied", "expired", "cancelled"]);
const ID_PATTERN = /^[A-Za-z0-9_-]{8,80}$/;
const DEVICE_ID_PATTERN = /^[A-Za-z0-9_-]{8,64}$/;
const MAX_APPROVAL_MS = 30 * 60_000;
const DEFAULT_APPROVAL_MS = 10 * 60_000;
const KEEP_MS = 7 * 24 * 60 * 60_000;
const MAX_ROWS_PER_USER = 300;
const REQUEST_TYPES = new Set(["handoff", "send", "action"]);
const DEFAULT_REQUEST_MS = 10 * 60_000;
/** A request picked up but never reported back counts as expired after this long. */
const RUN_MS = 60 * 60_000;
const MAX_PENDING_REQUESTS = 30;
const MAX_PAYLOAD_BYTES = 8 * 1024;

const clean = (value, max) => String(value ?? "").replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, "").trim().slice(0, max);

function publicTask(row, now = Date.now()) {
  const expired = row.kind === "approval" && row.status === "waiting" && row.expires_at !== null && Number(row.expires_at) <= now;
  return {
    id: row.id,
    kind: row.kind,
    title: row.title,
    detail: row.detail || "",
    status: expired ? "expired" : row.status,
    device: { id: row.device_id, name: row.device_name },
    createdAt: Number(row.created_at),
    updatedAt: Number(row.updated_at),
    expiresAt: row.expires_at === null ? null : Number(row.expires_at),
    decidedAt: row.decided_at === null ? null : Number(row.decided_at),
    decidedBy: row.decided_by || null,
  };
}

function parseJson(value) {
  try {
    return value ? JSON.parse(value) : null;
  } catch {
    return null;
  }
}

/** A request between devices as the apps see it. A pending one past its time, or a picked-up one never reported, reads as expired. */
function publicRequest(row, now = Date.now()) {
  const expired = (row.status === "pending" && Number(row.expires_at) <= now) || (row.status === "running" && Number(row.updated_at) + RUN_MS <= now);
  const payload = parseJson(row.payload) || {};
  return {
    id: row.id,
    type: payload.type,
    title: row.title,
    detail: row.detail || "",
    status: expired ? "expired" : row.status,
    from: { id: row.device_id, name: row.device_name },
    target: { deviceId: row.target_device_id || null, capability: row.target_capability || null },
    payload,
    result: parseJson(row.result),
    claimedBy: row.claimed_by_device_id ? { id: row.claimed_by_device_id, name: row.decided_by || "" } : null,
    createdAt: Number(row.created_at),
    updatedAt: Number(row.updated_at),
    expiresAt: Number(row.expires_at),
  };
}

const idLike = (value) => {
  const text = String(value ?? "");
  return /^[A-Za-z0-9_.:-]{1,100}$/.test(text) ? text : null;
};

/**
 * What a request carries, by type; anything else is dropped. Plain data only:
 * a handoff names the chat (its messages sync through the account), a file is
 * a reference to a document already in the account, never its bytes.
 */
function readPayload(type, body) {
  const fail = (message) => { throw Object.assign(new Error(message), { status: 400 }); };
  if (type === "handoff") {
    const view = ["chat", "project", "research"].includes(body?.view) ? body.view : "chat";
    const payload = { type, view, chatId: idLike(body?.chatId), projectId: idLike(body?.projectId), researchId: idLike(body?.researchId), lastMessageId: idLike(body?.lastMessageId), title: clean(body?.title, 140) };
    if (view === "chat" && !payload.chatId) fail("Say which chat to continue.");
    if (view === "project" && !payload.projectId) fail("Say which project to open.");
    if (view === "research" && !payload.researchId) fail("Say which research to open.");
    return payload;
  }
  if (type === "send") {
    const what = ["link", "text", "file"].includes(body?.kind) ? body.kind : fail("kind must be link, text or file.");
    if (what === "link") {
      let url;
      try {
        url = new URL(String(body?.url || ""));
      } catch {
        fail("That isn't a web address.");
      }
      if (!["http:", "https:"].includes(url.protocol) || url.href.length > 2000) fail("Only http and https links can be sent.");
      return { type, kind: what, url: url.href, text: clean(body?.text, 300) };
    }
    if (what === "text") {
      const text = String(body?.text ?? "").replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, "").trim().slice(0, 4000);
      if (!text) fail("There's nothing to send.");
      return { type, kind: what, text };
    }
    const name = clean(body?.name, 200);
    if (!name) fail("Name the file.");
    return { type, kind: what, name, documentId: idLike(body?.documentId), fileId: idLike(body?.fileId), path: clean(body?.path, 500) };
  }
  const instruction = clean(body?.instruction, 2000);
  if (!instruction) fail("Say what the other device should do.");
  return { type, instruction };
}

function readDevice(body) {
  const id = String(body?.deviceId || "");
  if (!DEVICE_ID_PATTERN.test(id)) throw Object.assign(new Error("deviceId must be 8–64 letters, digits, - or _."), { status: 400 });
  return { id, name: clean(body?.deviceName, 60) || "Another device" };
}

/**
 * A request write and its "deviceRequests" bump in one transaction, so the
 * other devices' change feed reports it exactly when it commits (and never a
 * change that rolled back).
 */
async function writeRequest(db, userId, sql, params) {
  return db.transaction(async (query) => {
    const result = await query(sql, params);
    if (result.rowCount) await recordChange(query, userId, "deviceRequests");
    return result;
  });
}

function createDeviceTaskRouter({ now = () => Date.now(), emit = emitUserEvent, changed = (db, userId) => noteChange(db, userId, "deviceTasks") } = {}) {
  const router = express.Router();
  const withUser = (handler) => async (req, res) => {
    const account = res.locals.hannahAccount;
    if (!account || account.via !== "session") return res.status(401).json({ error: "Sign in to see tasks across your devices.", reason: "signin-required" });
    const db = await getDatabase().catch(() => null);
    if (!db) return res.status(503).json({ error: "Tasks across devices need the account database." });
    try {
      return await handler(req, res, db, account);
    } catch (error) {
      if (!error.status) console.error(`Device task request failed (${error?.code || error?.name || "error"}).`);
      return res.status(error.status || 500).json({ error: error.status ? error.message : "The task request failed.", ...(error.reason ? { reason: error.reason } : {}) });
    }
  };
  const taskId = (req) => {
    const id = String(req.params.id || "");
    if (!ID_PATTERN.test(id)) throw Object.assign(new Error("Unknown task."), { status: 404 });
    return id;
  };
  const load = async (db, userId, id) => (await db.query("SELECT * FROM hannah_device_tasks WHERE id = $1 AND user_id = $2", [id, userId])).rows[0];

  router.get("/account/tasks", withUser(async (req, res, db, account) => {
    const since = Number(req.query.since);
    const from = Number.isFinite(since) && since > 0 ? since : now() - 24 * 60 * 60_000;
    const { rows } = await db.query("SELECT * FROM hannah_device_tasks WHERE user_id = $1 AND updated_at > $2 AND kind <> 'request' ORDER BY updated_at DESC LIMIT 50", [account.id, from]);
    const at = now();
    res.json({ tasks: rows.map((row) => publicTask(row, at)), serverTime: at });
  }));

  router.get("/account/tasks/:id", withUser(async (req, res, db, account) => {
    const row = await load(db, account.id, taskId(req));
    if (!row || row.kind === "request") return res.status(404).json({ error: "Unknown task." });
    res.json({ task: publicTask(row, now()) });
  }));

  // The device running a task creates and updates it; an approval is created once.
  router.put("/account/tasks/:id", withUser(async (req, res, db, account) => {
    const id = taskId(req);
    const device = readDevice(req.body);
    const kind = req.body?.kind === "approval" ? "approval" : "task";
    const title = clean(req.body?.title, 140);
    const detail = clean(req.body?.detail, 2000);
    const at = now();
    const existing = await load(db, account.id, id);

    if (kind === "approval") {
      if (existing && existing.kind !== "approval") return res.status(409).json({ error: "This id is already used for something else." });
      if (existing) {
        // The asking device may withdraw its own request (for example after the
        // user answered on that device); nothing else changes an approval here.
        if (req.body?.status !== "cancelled") return res.status(409).json({ error: "This approval already exists.", task: publicTask(existing, at) });
        const withdrawn = await db.query("UPDATE hannah_device_tasks SET status = 'cancelled', updated_at = $1 WHERE id = $2 AND user_id = $3 AND status = 'waiting'", [at, id, account.id]);
        if (withdrawn.rowCount) await changed(db, account.id);
        return res.json({ task: publicTask(await load(db, account.id, id), at) });
      }
      if (!title) return res.status(400).json({ error: "Say what needs approval." });
      const ttl = Math.min(MAX_APPROVAL_MS, Math.max(60_000, Number(req.body?.expiresInMs) || DEFAULT_APPROVAL_MS));
      await prune(db, account.id, at);
      await db.query(
        "INSERT INTO hannah_device_tasks (id, user_id, device_id, device_name, kind, title, detail, status, created_at, updated_at, expires_at) VALUES ($1, $2, $3, $4, 'approval', $5, $6, 'waiting', $7, $7, $8)",
        [id, account.id, device.id, device.name, title, detail, at, at + ttl],
      );
      await changed(db, account.id);
      // Lets the user forward approval requests to a phone (ntfy, Slack…) with a webhook.
      void emit(account.id, "approval.requested", { id, title, device: device.name, expiresAt: new Date(at + ttl).toISOString() });
      return res.status(201).json({ task: publicTask(await load(db, account.id, id), at) });
    }

    const status = String(req.body?.status || "running");
    if (!TASK_STATUSES.has(status)) return res.status(400).json({ error: `status must be one of ${[...TASK_STATUSES].join(", ")}.` });
    if (existing) {
      if (existing.kind !== "task" || existing.device_id !== device.id) return res.status(409).json({ error: "Only the device running this task can update it." });
      await db.query("UPDATE hannah_device_tasks SET title = $1, detail = $2, status = $3, updated_at = $4 WHERE id = $5 AND user_id = $6", [title || existing.title, detail, status, at, id, account.id]);
      await changed(db, account.id);
      return res.json({ task: publicTask(await load(db, account.id, id), at) });
    }
    if (!title) return res.status(400).json({ error: "Give the task a title." });
    await prune(db, account.id, at);
    await db.query(
      "INSERT INTO hannah_device_tasks (id, user_id, device_id, device_name, kind, title, detail, status, created_at, updated_at) VALUES ($1, $2, $3, $4, 'task', $5, $6, $7, $8, $8)",
      [id, account.id, device.id, device.name, title, detail, status, at],
    );
    await changed(db, account.id);
    res.status(201).json({ task: publicTask(await load(db, account.id, id), at) });
  }));

  // Approve or deny from any signed-in device. First answer wins.
  router.post("/account/tasks/:id/decision", withUser(async (req, res, db, account) => {
    const id = taskId(req);
    const device = readDevice(req.body);
    if (typeof req.body?.approve !== "boolean") return res.status(400).json({ error: "approve must be true or false." });
    const at = now();
    const status = req.body.approve ? "approved" : "denied";
    const result = await db.query(
      "UPDATE hannah_device_tasks SET status = $1, decided_at = $2, decided_by = $3, updated_at = $2 WHERE id = $4 AND user_id = $5 AND kind = 'approval' AND status = 'waiting' AND expires_at > $2",
      [status, at, device.name, id, account.id],
    );
    if (result.rowCount) await changed(db, account.id);
    const row = await load(db, account.id, id);
    if (!row) return res.status(404).json({ error: "Unknown task." });
    if (!result.rowCount) {
      const current = publicTask(row, at);
      const message = current.status === "expired" ? "This request expired before anyone answered." : APPROVAL_FINAL.has(current.status) ? `This was already ${current.status}${current.decidedBy ? ` on ${current.decidedBy}` : ""}.` : "This task doesn't take approvals.";
      return res.status(409).json({ error: message, task: current });
    }
    res.json({ task: publicTask(row, at) });
  }));

  router.delete("/account/tasks/:id", withUser(async (req, res, db, account) => {
    const result = await db.query("DELETE FROM hannah_device_tasks WHERE id = $1 AND user_id = $2 AND kind <> 'request' AND NOT (kind = 'approval' AND status = 'waiting')", [taskId(req), account.id]);
    if (result.rowCount) await changed(db, account.id);
    res.json({ ok: true, removed: result.rowCount > 0 });
  }));

  // Requests between devices ------------------------------------------------------
  const requestId = (req) => {
    const id = String(req.params.id || "");
    if (!ID_PATTERN.test(id)) throw Object.assign(new Error("Unknown request."), { status: 404 });
    return id;
  };
  const loadRequest = async (db, userId, id) => {
    const row = await load(db, userId, id);
    return row && row.kind === "request" ? row : null;
  };
  /** Whether a request is for this device: aimed at it, or at a capability it registered. */
  const isFor = (row, device) => row.device_id !== device.id && (row.target_device_id ? row.target_device_id === device.id : parseCapabilities(device.capabilities).includes(row.target_capability));
  const refusal = (row, at) => {
    const current = publicRequest(row, at);
    const message = current.status === "expired" ? "This request expired." : current.status === "cancelled" ? "This request was withdrawn." : current.claimedBy ? `${current.claimedBy.name || "Another device"} already took this request.` : `This request is already ${current.status}.`;
    return { error: message, request: current };
  };

  // What this device should see: requests waiting for it, the ones it took, and the ones it sent.
  // The apps fetch this when GET /account/changes reports "deviceRequests", and once a minute as a fallback.
  router.get("/account/requests", withUser(async (req, res, db, account) => {
    const device = await requireOwnDevice(db, account, req.query.deviceId);
    const at = now();
    const since = Number(req.query.since);
    const from = Number.isFinite(since) && since > 0 ? since : at - 24 * 60 * 60_000;
    // One query. At most MAX_ROWS_PER_USER rows can match.
    const { rows } = await db.query(
      `SELECT * FROM hannah_device_tasks WHERE user_id = $1 AND kind = 'request'
         AND ((status = 'pending' AND expires_at > $2) OR (status = 'running' AND claimed_by_device_id = $3) OR (device_id = $3 AND updated_at > $4))
       ORDER BY updated_at DESC LIMIT ${MAX_ROWS_PER_USER}`,
      [account.id, at, device.id, from],
    );
    const pending = rows.filter((row) => row.status === "pending" && Number(row.expires_at) > at).sort((a, b) => Number(a.created_at) - Number(b.created_at)).slice(0, 50);
    const taken = rows.filter((row) => row.status === "running" && row.claimed_by_device_id === device.id).slice(0, 10);
    const sent = rows.filter((row) => row.device_id === device.id && Number(row.updated_at) > from).slice(0, 30);
    res.json({
      incoming: pending.filter((row) => isFor(row, device)).map((row) => publicRequest(row, at)),
      running: taken.map((row) => publicRequest(row, at)),
      sent: sent.map((row) => publicRequest(row, at)),
      serverTime: at,
    });
  }));

  router.get("/account/requests/:id", withUser(async (req, res, db, account) => {
    const row = await loadRequest(db, account.id, requestId(req));
    if (!row) return res.status(404).json({ error: "Unknown request." });
    res.json({ request: publicRequest(row, now()) });
  }));

  router.post("/account/requests", withUser(async (req, res, db, account) => {
    const sender = await requireOwnDevice(db, account, req.body?.deviceId);
    const type = String(req.body?.type || "");
    if (!REQUEST_TYPES.has(type)) return res.status(400).json({ error: "type must be handoff, send or action." });
    const id = req.body?.id === undefined ? `req-${randomUUID()}` : String(req.body.id);
    if (!ID_PATTERN.test(id)) return res.status(400).json({ error: "id must be 8–80 letters, digits, - or _." });
    const payload = readPayload(type, req.body?.payload);
    const serialized = JSON.stringify(payload);
    if (Buffer.byteLength(serialized, "utf8") > MAX_PAYLOAD_BYTES) return res.status(413).json({ error: "This is too big to send to another device." });
    const targetDeviceId = req.body?.target?.deviceId ? String(req.body.target.deviceId) : null;
    const capability = req.body?.target?.capability ? String(req.body.target.capability) : null;
    if (capability && !CAPABILITIES.has(capability)) return res.status(400).json({ error: `capability must be one of ${[...CAPABILITIES].join(", ")}.` });
    if (!targetDeviceId && !capability) return res.status(400).json({ error: "Say which device, or what it must be able to do." });
    const at = now();
    const devices = (await listDevices(db, account.id)).map((row) => ({ row, info: publicDevice(row, at) }));
    const eligible = devices.filter(({ row, info }) => row.id !== sender.id && info.signedIn && (!capability || info.capabilities.includes(capability)));
    let target = null;
    if (targetDeviceId) {
      target = devices.find(({ row }) => row.id === targetDeviceId);
      if (!target || targetDeviceId === sender.id) return res.status(404).json({ error: "That isn't one of your other devices.", reason: "unknown-device" });
      if (!target.info.signedIn) return res.status(409).json({ error: `${target.row.name} is signed out.`, reason: "device-signed-out" });
      if (capability && !target.info.capabilities.includes(capability)) return res.status(409).json({ error: `${target.row.name} can't do that (${capability.replace(/_/g, " ")}).`, reason: "not-capable" });
    } else if (!eligible.length) {
      return res.status(409).json({ error: `None of your other signed-in devices can do that (${capability.replace(/_/g, " ")}).`, reason: "no-capable-device" });
    }
    const { rows } = await db.query("SELECT COUNT(*) AS count FROM hannah_device_tasks WHERE user_id = $1 AND kind = 'request' AND status = 'pending' AND expires_at > $2", [account.id, at]);
    if (Number(rows[0]?.count) >= MAX_PENDING_REQUESTS) return res.status(429).json({ error: "Too many requests are waiting for your devices. Let some finish or expire first." });
    if (await load(db, account.id, id)) return res.status(409).json({ error: "This request was already sent." });
    const ttl = Math.min(MAX_APPROVAL_MS, Math.max(60_000, Number(req.body?.expiresInMs) || DEFAULT_REQUEST_MS));
    const title = clean(req.body?.title, 140) || (type === "handoff" ? "Continue here" : type === "send" ? "Sent from another device" : clean(payload.instruction, 140));
    await prune(db, account.id, at);
    await writeRequest(db, account.id,
      "INSERT INTO hannah_device_tasks (id, user_id, device_id, device_name, kind, title, detail, status, created_at, updated_at, expires_at, target_device_id, target_capability, payload) VALUES ($1, $2, $3, $4, 'request', $5, $6, 'pending', $7, $7, $8, $9, $10, $11)",
      [id, account.id, sender.id, sender.name, title, type, at, at + ttl, targetDeviceId, capability, serialized],
    );
    res.status(201).json({
      request: publicRequest(await load(db, account.id, id), at),
      // Who can take it, so the asking device can say where it went and whether anything there is open to see it.
      candidates: (target ? [target] : eligible).map(({ info }) => ({ id: info.id, name: info.name, kind: info.kind, online: info.online })),
    });
  }));

  // The receiving device takes the request: only one device can, and only before it expires.
  // A handoff or something sent is done once it's opened; an action runs until the device reports.
  router.post("/account/requests/:id/claim", withUser(async (req, res, db, account) => {
    const device = await requireOwnDevice(db, account, req.body?.deviceId);
    const id = requestId(req);
    const row = await loadRequest(db, account.id, id);
    if (!row) return res.status(404).json({ error: "Unknown request." });
    if (!isFor(row, device)) return res.status(403).json({ error: "This request is for another device." });
    const at = now();
    const opens = row.detail !== "action";
    const result = await writeRequest(db, account.id,
      "UPDATE hannah_device_tasks SET status = $1, claimed_by_device_id = $2, decided_by = $3, decided_at = $4, updated_at = $4, result = $5 WHERE id = $6 AND user_id = $7 AND kind = 'request' AND status = 'pending' AND expires_at > $4",
      [opens ? "done" : "running", device.id, device.name, at, opens ? JSON.stringify({ detail: `Opened on ${device.name}.` }) : null, id, account.id],
    );
    const latest = await loadRequest(db, account.id, id);
    if (!result.rowCount) return res.status(409).json(refusal(latest, at));
    res.json({ request: publicRequest(latest, at) });
  }));

  router.post("/account/requests/:id/decline", withUser(async (req, res, db, account) => {
    const device = await requireOwnDevice(db, account, req.body?.deviceId);
    const id = requestId(req);
    const row = await loadRequest(db, account.id, id);
    if (!row) return res.status(404).json({ error: "Unknown request." });
    if (!isFor(row, device)) return res.status(403).json({ error: "This request is for another device." });
    const at = now();
    const reason = clean(req.body?.reason, 300);
    const result = await writeRequest(db, account.id,
      "UPDATE hannah_device_tasks SET status = 'declined', claimed_by_device_id = $1, decided_by = $2, decided_at = $3, updated_at = $3, result = $4 WHERE id = $5 AND user_id = $6 AND kind = 'request' AND ((status = 'pending' AND expires_at > $3) OR (status = 'running' AND claimed_by_device_id = $1))",
      [device.id, device.name, at, JSON.stringify({ detail: reason || `Declined on ${device.name}.` }), id, account.id],
    );
    const latest = await loadRequest(db, account.id, id);
    if (!result.rowCount) return res.status(409).json(refusal(latest, at));
    res.json({ request: publicRequest(latest, at) });
  }));

  // The device that took an action reports how it went, once.
  router.post("/account/requests/:id/result", withUser(async (req, res, db, account) => {
    const device = await requireOwnDevice(db, account, req.body?.deviceId);
    const id = requestId(req);
    const status = String(req.body?.status || "");
    if (status !== "done" && status !== "failed") return res.status(400).json({ error: "status must be done or failed." });
    const detail = clean(req.body?.detail, 4000);
    const at = now();
    const result = await writeRequest(db, account.id,
      "UPDATE hannah_device_tasks SET status = $1, result = $2, updated_at = $3 WHERE id = $4 AND user_id = $5 AND kind = 'request' AND status = 'running' AND claimed_by_device_id = $6",
      [status, JSON.stringify({ detail }), at, id, account.id, device.id],
    );
    const latest = await loadRequest(db, account.id, id);
    if (!latest) return res.status(404).json({ error: "Unknown request." });
    if (!result.rowCount) return res.status(409).json(refusal(latest, at));
    res.json({ request: publicRequest(latest, at) });
  }));

  // Withdraw a request from any of the account's devices while it's still open.
  router.post("/account/requests/:id/cancel", withUser(async (req, res, db, account) => {
    await requireOwnDevice(db, account, req.body?.deviceId);
    const id = requestId(req);
    const at = now();
    const result = await writeRequest(db, account.id, "UPDATE hannah_device_tasks SET status = 'cancelled', updated_at = $1 WHERE id = $2 AND user_id = $3 AND kind = 'request' AND status IN ('pending', 'running')", [at, id, account.id]);
    const latest = await loadRequest(db, account.id, id);
    if (!latest) return res.status(404).json({ error: "Unknown request." });
    if (!result.rowCount) return res.status(409).json(refusal(latest, at));
    res.json({ request: publicRequest(latest, at) });
  }));

  return router;
}

async function prune(db, userId, at) {
  await db.query("DELETE FROM hannah_device_tasks WHERE user_id = $1 AND updated_at < $2", [userId, at - KEEP_MS]);
  const { rows } = await db.query("SELECT COUNT(*) AS count FROM hannah_device_tasks WHERE user_id = $1", [userId]);
  const extra = Number(rows[0]?.count) - MAX_ROWS_PER_USER + 1;
  if (extra > 0) {
    // Never something a device is still waiting on: an open approval or request.
    await db.query("DELETE FROM hannah_device_tasks WHERE id IN (SELECT id FROM hannah_device_tasks WHERE user_id = $1 AND NOT (kind = 'approval' AND status = 'waiting') AND NOT (kind = 'request' AND status IN ('pending', 'running')) ORDER BY updated_at ASC LIMIT $2)", [userId, extra]);
  }
}

module.exports = { createDeviceTaskRouter, publicRequest, publicTask };
