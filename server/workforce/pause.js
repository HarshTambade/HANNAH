"use strict";

/**
 * The account-level assistant pause ("Pause all assistants").
 *
 * One switch per account, stored in the account database (not the browser),
 * so every server process sees it. While it is on:
 *   - the runner holds queued tasks (they stay queued, with a note) and a
 *     running task stops at its next checkpoint as paused;
 *   - routines don't fire (a schedule moves on, the skip is recorded);
 *   - proactive suggestions aren't created;
 *   - local desktop jobs aren't handed to the desktop app.
 * Nothing resumes by itself: turning it off is an explicit call by a signed-in
 * person, and tasks that were paused stay paused until the person resumes them.
 * Both changes are recorded as workforce events.
 */
const express = require("express");
const { clean, fail, readBody, recordEvent, withAccount } = require("./common");

const HELD_NOTE = "HANNAH's assistants are paused for this account. Resume them to run this work.";

function publicPause(row) {
  const paused = Boolean(row && Number(row.paused) === 1);
  return {
    paused,
    reason: paused ? row.reason || "" : "",
    since: paused && row.since !== null && row.since !== undefined ? Number(row.since) : null,
    updatedAt: row?.updated_at === null || row?.updated_at === undefined ? null : Number(row.updated_at),
  };
}

async function pauseState(db, userId) {
  const row = (await db.query("SELECT * FROM hannah_assistant_pause WHERE user_id = $1", [userId])).rows[0];
  return publicPause(row);
}

async function isPaused(db, userId) {
  return (await pauseState(db, userId)).paused;
}

/**
 * Turn the pause on or off. Returns the new state, how many running tasks were
 * paused, and how many tasks were left waiting for an approval: those keep
 * that status (the person still decides them), and approving one doesn't run
 * it while the pause is on, because the runner holds every run.
 */
async function setPause(db, userId, { paused, reason = "" }) {
  const at = Date.now();
  const before = await pauseState(db, userId);
  const note = clean(reason, 300);
  if (paused) {
    const since = before.paused ? before.since : at;
    await db.query(
      `INSERT INTO hannah_assistant_pause (user_id, paused, reason, since, updated_at) VALUES ($1, 1, $2, $3, $4)
       ON CONFLICT (user_id) DO UPDATE SET paused = 1, reason = excluded.reason, since = excluded.since, updated_at = excluded.updated_at`,
      [userId, note, since, at],
    );
    // Running work stops at its next checkpoint; marking it paused now means a
    // runner on another server sees it too, and the screen shows it at once.
    const stopped = await db.query(
      "UPDATE hannah_workforce_tasks SET status = 'paused', error = $1, updated_at = $2 WHERE user_id = $3 AND status = 'running'",
      [HELD_NOTE, at, userId],
    );
    const waiting = Number((await db.query("SELECT COUNT(*) AS count FROM hannah_workforce_tasks WHERE user_id = $1 AND status = 'waiting-approval'", [userId])).rows[0]?.count || 0);
    if (!before.paused) await recordEvent(db, userId, "assistant.paused", { severity: "medium", detail: { reason: note || null, runningTasksPaused: stopped.rowCount || 0, waitingApprovalHeld: waiting } });
    return { state: await pauseState(db, userId), tasksPaused: stopped.rowCount || 0, tasksWaitingApproval: waiting };
  }
  await db.query(
    `INSERT INTO hannah_assistant_pause (user_id, paused, reason, since, updated_at) VALUES ($1, 0, NULL, NULL, $2)
     ON CONFLICT (user_id) DO UPDATE SET paused = 0, reason = NULL, since = NULL, updated_at = excluded.updated_at`,
    [userId, at],
  );
  if (before.paused) await recordEvent(db, userId, "assistant.resumed", { detail: { pausedSince: before.since, reason: note || null } });
  return { state: await pauseState(db, userId), tasksPaused: 0, tasksWaitingApproval: 0 };
}

function createPauseRouter() {
  const router = express.Router();

  router.get("/workforce/pause", withAccount(async (_req, res, db, account) => {
    const state = await pauseState(db, account.id);
    // Held work: queued and paused tasks, and tasks waiting for an approval (they
    // stay waiting, and don't run after approval until the pause is off).
    const held = state.paused
      ? Number((await db.query("SELECT COUNT(*) AS count FROM hannah_workforce_tasks WHERE user_id = $1 AND status IN ('queued', 'paused', 'waiting-approval')", [account.id])).rows[0]?.count || 0)
      : 0;
    res.json({ ...state, heldTasks: held });
  }));

  router.post("/workforce/pause", withAccount(async (req, res, db, account) => {
    const body = readBody(req);
    if (typeof body.paused !== "boolean") throw fail(400, "Send paused: true to pause every assistant, or paused: false to resume.", "invalid");
    // Anyone signed in to the account can stop the assistants; only a person in a
    // signed-in session can let them start again.
    if (!body.paused && account.via !== "session") throw fail(403, "Only a signed-in person can resume the assistants.", "person-required");
    const { state, tasksPaused, tasksWaitingApproval } = await setPause(db, account.id, { paused: body.paused, reason: body.reason });
    const waitingNote = tasksWaitingApproval
      ? ` ${tasksWaitingApproval} task${tasksWaitingApproval === 1 ? " is" : "s are"} waiting for your approval and stay${tasksWaitingApproval === 1 ? "s" : ""} that way; approving won't run ${tasksWaitingApproval === 1 ? "it" : "them"} until you resume.`
      : "";
    res.json({
      ...state,
      tasksPaused,
      tasksWaitingApproval,
      note: state.paused
        ? `Every assistant is paused.${tasksPaused ? ` ${tasksPaused} running task${tasksPaused === 1 ? " was" : "s were"} paused.` : ""}${waitingNote} Queued work, routines, suggestions and desktop jobs wait until you resume.`
        : "Assistants resumed. Paused tasks stay paused until you resume each one.",
    });
  }));

  return router;
}

module.exports = { HELD_NOTE, createPauseRouter, isPaused, pauseState, publicPause, setPause };
