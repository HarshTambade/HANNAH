"use strict";

/**
 * Live sync: what changed in an account, and when.
 *
 * Every account-data write (PUT /api/account/data/:namespace) bumps the
 * account's change sequence in the same transaction, and records the new
 * number against that namespace; device-task writes do the same for the
 * "deviceTasks" namespace, the device registry for "devices" and requests
 * between devices for "deviceRequests". A device keeps the last number it saw and asks
 * GET /api/account/changes?since=N, which answers at once when something
 * changed after N, and otherwise checks the database every ~1.5 seconds for up
 * to ~25 seconds before answering with nothing new.
 *
 * The database is the only source of truth: there is no in-memory pub/sub, so
 * this works the same on several serverless instances without sticky sessions
 * (Vercel and Neon) and on one self-hosted Node process (SQLite, PGlite or
 * Postgres), and it needs no WebSocket. 25 seconds is well under serverless
 * time limits and under the idle timeouts of common proxies.
 */

const express = require("express");
const { getDatabase } = require("./db");

const POLL_MS = 1_500;
/** 25 seconds; an operator whose host ends requests sooner can lower it with HANNAH_LIVE_SYNC_WAIT_SECONDS (1–25). */
const MAX_WAIT_MS = Math.max(1, Math.min(25, Number(process.env.HANNAH_LIVE_SYNC_WAIT_SECONDS) || 25)) * 1000;
/**
 * Namespaces outside account data that also report changes: device tasks and
 * approvals, the device registry (account-devices.js) and requests between
 * devices (device-tasks.js).
 */
const EXTRA_NAMESPACES = ["deviceTasks", "devices", "deviceRequests"];

/**
 * Bump the account's sequence and record it for each namespace. `query` is the
 * transaction's query function when there is one, so the bump commits or rolls
 * back with the write. Returns the new sequence number.
 *
 * Postgres: the upsert locks the account's counter row until the transaction
 * ends, so a later number is never visible before an earlier one.
 */
async function recordChange(query, userId, namespaces, now = Date.now()) {
  const { rows } = await query(
    `INSERT INTO hannah_account_seq (user_id, seq, updated_at) VALUES ($1, 1, $2)
     ON CONFLICT (user_id) DO UPDATE SET seq = hannah_account_seq.seq + 1, updated_at = excluded.updated_at
     RETURNING seq`,
    [userId, now],
  );
  const seq = Number(rows[0]?.seq);
  for (const namespace of [].concat(namespaces)) {
    await query(
      `INSERT INTO hannah_account_changes (user_id, namespace, seq, changed_at) VALUES ($1, $2, $3, $4)
       ON CONFLICT (user_id, namespace) DO UPDATE SET seq = excluded.seq, changed_at = excluded.changed_at`,
      [userId, namespace, seq, now],
    );
  }
  return seq;
}

/** Bump outside a transaction (device tasks). Never throws: a missed bump only delays the other devices until their next poll or timer. */
async function noteChange(db, userId, namespaces) {
  try {
    return await db.transaction((query) => recordChange(query, userId, namespaces));
  } catch (error) {
    console.error(`Change sequence update failed (${error?.code || error?.name || "error"}).`);
    return null;
  }
}

async function currentSeq(db, userId) {
  const { rows } = await db.query("SELECT seq FROM hannah_account_seq WHERE user_id = $1", [userId]);
  return rows[0] ? Number(rows[0].seq) : 0;
}

/**
 * What changed after `since`: the namespaces, and for account-data namespaces
 * the version now stored, so a device that already has that version can skip
 * reading it again.
 */
async function changesSince(db, userId, since) {
  const { rows } = await db.query(
    `SELECT c.namespace, c.seq, d.version FROM hannah_account_changes c
     LEFT JOIN hannah_user_data d ON d.user_id = c.user_id AND d.namespace = c.namespace
     WHERE c.user_id = $1 AND c.seq > $2 ORDER BY c.seq`,
    [userId, since],
  );
  const versions = {};
  for (const row of rows) if (row.version !== null && row.version !== undefined) versions[row.namespace] = Number(row.version);
  return { namespaces: rows.map((row) => row.namespace), versions };
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/**
 * GET /api/account/changes
 *   no since       → { seq, namespaces: [] } at once: where to start from.
 *   since=N        → { seq, namespaces, versions } as soon as something changed
 *                    after N, or { seq: N, namespaces: [] } after the wait.
 *   since above the account's sequence (the database was reset) →
 *                    { seq, namespaces: <all>, reset: true }: sync everything.
 *   wait=S         → wait at most S seconds (0–25, default 25).
 */
function createAccountChangesRouter({ namespaces, pollMs = POLL_MS, maxWaitMs = MAX_WAIT_MS, now = () => Date.now() } = {}) {
  const router = express.Router();
  const known = [...(namespaces || require("./accounts").SYNC_NAMESPACES), ...EXTRA_NAMESPACES];

  router.get("/account/changes", async (req, res) => {
    const account = res.locals.hannahAccount;
    if (!account) return res.status(401).json({ error: "Sign in to sync.", reason: "signin-required" });
    if (account.via !== "session") return res.status(403).json({ error: "Sync from the app, not with an API key." });
    const db = await getDatabase().catch(() => null);
    if (!db) return res.status(503).json({ error: "Live sync needs the account database.", reason: "database-unavailable" });
    res.setHeader("Cache-Control", "no-store");

    const raw = req.query.since;
    const since = raw === undefined || raw === "" ? null : Number(raw);
    if (since !== null && (!Number.isSafeInteger(since) || since < 0)) return res.status(400).json({ error: "since must be the seq from the last answer." });
    const waitParam = req.query.wait === undefined ? maxWaitMs : Number(req.query.wait) * 1000;
    const waitMs = Number.isFinite(waitParam) ? Math.max(0, Math.min(maxWaitMs, waitParam)) : maxWaitMs;

    let closed = false;
    res.on("close", () => { closed = true; });
    try {
      let seq = await currentSeq(db, account.id);
      if (since === null) return res.json({ seq, namespaces: [] });
      if (since > seq) return res.json({ seq, namespaces: known, reset: true });
      const deadline = now() + waitMs;
      while (seq <= since && !closed && now() < deadline) {
        await sleep(Math.min(pollMs, Math.max(0, deadline - now())));
        if (closed) return undefined;
        seq = await currentSeq(db, account.id);
      }
      if (closed) return undefined;
      if (seq <= since) return res.json({ seq: since, namespaces: [] });
      const changes = await changesSince(db, account.id, since);
      return res.json({ seq, ...changes });
    } catch (error) {
      console.error(`Change poll failed (${error?.code || error?.name || "error"}).`);
      if (!res.headersSent && !closed) return res.status(503).json({ error: "The account database is unavailable right now.", reason: "database-unavailable" });
      return undefined;
    }
  });

  return router;
}

module.exports = { EXTRA_NAMESPACES, changesSince, createAccountChangesRouter, currentSeq, noteChange, recordChange };
