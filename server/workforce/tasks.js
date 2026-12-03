"use strict";

/**
 * Workforce tasks and delegation.
 *
 * A task has one owner, one assigned teammate and an auditable parent. A parent
 * can delegate child tasks to other teammates; depth is capped at three and a
 * single parent at eight children, so delegation can't loop or fan out without
 * bound. Dependencies are explicit and may only point at tasks of the same
 * owner. Completing a task records what the teammate says it produced; a
 * different teammate can verify it, and both records are kept.
 */
const express = require("express");
const {
  TASK_STATUSES, asArray, asObject, canUseBot, clean, cleanMultiline, fail, id, parse, readBody,
  recordEvent, requireId, withAccount,
} = require("./common");
const { assertTaskAllowance } = require("./usage");

const MAX_DEPTH = 3;
const MAX_CHILDREN = 8;
const FINAL = new Set(["completed", "cancelled", "failed"]);
const TRANSITIONS = {
  queued: new Set(["running", "waiting-approval", "paused", "blocked", "cancelled", "failed"]),
  running: new Set(["waiting-approval", "paused", "blocked", "failed", "completed", "cancelled"]),
  "waiting-approval": new Set(["queued", "running", "paused", "blocked", "failed", "cancelled"]),
  paused: new Set(["queued", "running", "cancelled", "failed"]),
  blocked: new Set(["queued", "running", "failed", "cancelled"]),
  failed: new Set(["queued", "cancelled"]),
  completed: new Set([]),
  cancelled: new Set([]),
};

function publicTask(row, extra = {}) {
  return {
    id: row.id,
    parentId: row.parent_id || null,
    botId: row.bot_id || null,
    teamId: row.team_id || null,
    title: row.title,
    objective: row.objective,
    status: row.status,
    depth: Number(row.depth),
    dependsOn: parse(row.depends_on, []),
    inputs: parse(row.inputs, null),
    deliverable: row.deliverable || "",
    acceptance: row.acceptance || "",
    deadline: row.deadline === null || row.deadline === undefined ? null : Number(row.deadline),
    priority: row.priority || "normal",
    project: row.project || "",
    result: parse(row.result, null),
    error: row.error || null,
    createdAt: Number(row.created_at),
    updatedAt: Number(row.updated_at),
    startedAt: row.started_at === null || row.started_at === undefined ? null : Number(row.started_at),
    finishedAt: row.finished_at === null || row.finished_at === undefined ? null : Number(row.finished_at),
    ...extra,
  };
}

async function loadTask(db, userId, taskId) {
  const row = (await db.query("SELECT * FROM hannah_workforce_tasks WHERE user_id = $1 AND id = $2", [userId, requireId(taskId, "task")])).rows[0];
  if (!row) throw fail(404, "That task doesn't exist.", "not-found");
  return row;
}

async function assertBot(db, userId, botId) {
  const bot = await canUseBot(db, userId, clean(botId, 80));
  if (!bot) throw fail(404, "That teammate doesn't exist.", "not-found");
  return bot;
}

function validateStatus(from, to) {
  if (!TASK_STATUSES.has(to)) throw fail(400, `status must be one of ${[...TASK_STATUSES].join(", ")}.`, "invalid");
  if (!TRANSITIONS[from]?.has(to)) throw fail(409, `A ${from} task can't become ${to}.`, "invalid-transition");
}

async function insertTask(db, userId, task, at) {
  const run = typeof db === "function" ? db : db.query.bind(db);
  await run(
    `INSERT INTO hannah_workforce_tasks (user_id, id, parent_id, bot_id, team_id, title, objective, status, depth, depends_on, inputs, deliverable, acceptance, deadline, priority, project, result, error, continuation, created_at, updated_at, started_at, finished_at)
     VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, NULL, NULL, NULL, $17, $17, NULL, NULL)`,
    [userId, task.id, task.parentId, task.botId, task.teamId, task.title, task.objective, task.status || "queued", task.depth, JSON.stringify(task.dependsOn || []),
      task.inputs ? JSON.stringify(task.inputs).slice(0, 50_000) : null, task.deliverable || "", task.acceptance || "", task.deadline || null, task.priority || "normal", task.project || "", at],
  );
}

async function reloadTask(db, userId, taskId) {
  return (await db.query("SELECT * FROM hannah_workforce_tasks WHERE user_id = $1 AND id = $2", [userId, taskId])).rows[0];
}

/**
 * What a cancelled task leaves behind is released: desktop jobs that haven't
 * started are cancelled, approvals nobody decided are closed, and a computer
 * session it held is ended. A job the desktop already claimed finishes there;
 * the desktop app shows it and can stop it.
 */
async function releaseTask(db, userId, taskId, at) {
  const jobs = await db.query("UPDATE hannah_workforce_local_jobs SET status = 'cancelled', updated_at = $1 WHERE user_id = $2 AND task_id = $3 AND status = 'pending'", [at, userId, taskId]);
  const approvals = await db.query("UPDATE hannah_workforce_approvals SET status = 'expired', reason = $1 WHERE user_id = $2 AND task_id = $3 AND status = 'pending'", ["The task was stopped before this was decided.", userId, taskId]);
  const sessions = await db.query("UPDATE hannah_computer_sessions SET status = 'ended', ended_at = $1, updated_at = $1 WHERE user_id = $2 AND task_id = $3 AND status NOT IN ('ended', 'failed')", [at, userId, taskId]);
  return { localJobsCancelled: jobs.rowCount || 0, approvalsClosed: approvals.rowCount || 0, sessionsEnded: sessions.rowCount || 0 };
}

/** A runner still holds this task (it is inside a step). Mirrors the runner's stale-run interval. */
function runLive(row) {
  return Boolean(row?.run_token) && Number(row.run_seen_at) >= Date.now() - 15 * 60_000;
}

function statusNote(from, to, { live = false } = {}) {
  if (from === "running" && to === "paused") return "Pausing. The step in progress finishes, then the run stops and keeps its place. Resume to continue from there.";
  if (from === "running" && to === "cancelled") return "Stopping. The step in progress finishes, then the run stops; nothing after it runs.";
  if (to === "paused") return "Paused. It won't run until you resume it.";
  if (to === "queued" && from === "paused" && live) return "Resumed. The step that was in progress is still finishing; the same run carries on after it, and no step runs twice.";
  if (to === "queued" && from === "paused") return "Resumed. It continues from its last completed step; finished steps aren't run again.";
  if (to === "cancelled") return "Stopped. Nothing more runs for this task.";
  return null;
}

const STEP_STATES = { completed: "completed", inFlight: "in-flight", next: "next", pending: "pending" };

/** The whole record of one task, scoped to its owner. */
async function inspectTask(db, userId, row) {
  const { publicApproval } = require("./approvals");
  const { publicArtifact } = require("./artifacts");
  const { publicJob } = require("./local");
  const { pauseState } = require("./pause");
  const { IRREVERSIBLE_STEPS } = require("./runner");
  const result = parse(row.result, null) || {};
  const progress = result.progress && typeof result.progress === "object" ? result.progress : null;
  const inputs = parse(row.inputs, {}) || {};
  const open = !FINAL.has(row.status);
  let plan;
  if (inputs.skillId) {
    const skill = (await db.query("SELECT * FROM hannah_workforce_skills WHERE user_id = $1 AND id = $2", [userId, clean(inputs.skillId, 80)])).rows[0];
    const steps = skill ? parse(skill.steps, []) : [];
    const completed = new Set(Array.isArray(progress?.completed) ? progress.completed : Array.isArray(result.completedSteps) ? result.completedSteps : []);
    let nextMarked = false;
    plan = {
      kind: "skill",
      skill: skill ? { id: skill.id, name: skill.name, version: Number(skill.version) || null, status: skill.status } : null,
      steps: steps.map((step, index) => {
        let state = STEP_STATES.pending;
        if (completed.has(step.id)) state = STEP_STATES.completed;
        else if (progress?.inFlight?.stepId === step.id) state = STEP_STATES.inFlight;
        else if (open && !nextMarked) { state = STEP_STATES.next; nextMarked = true; }
        if (state === STEP_STATES.inFlight) nextMarked = true;
        return { index: index + 1, id: step.id, title: step.title, action: step.action, irreversible: IRREVERSIBLE_STEPS.has(step.action), state };
      }),
    };
  } else if (row.bot_id) {
    // A model task has two real stages: ask the model, then save what it produced.
    const answered = progress?.stage === "answered";
    const done = row.status === "completed";
    plan = {
      kind: "model",
      steps: [
        { index: 1, id: "model", title: "Ask the teammate's model", action: "model.complete", irreversible: false, state: done || answered ? STEP_STATES.completed : open ? STEP_STATES.next : STEP_STATES.pending },
        { index: 2, id: "apply", title: "Save deliverables, memory and the result", action: "task.complete", irreversible: false, state: done ? STEP_STATES.completed : answered && open ? STEP_STATES.next : STEP_STATES.pending },
      ],
    };
  } else {
    plan = { kind: "plan", steps: [] };
  }
  const children = (await db.query("SELECT * FROM hannah_workforce_tasks WHERE user_id = $1 AND parent_id = $2 ORDER BY created_at", [userId, row.id])).rows.map((item) => publicTask(item));
  const approvals = (await db.query("SELECT * FROM hannah_workforce_approvals WHERE user_id = $1 AND task_id = $2 ORDER BY requested_at DESC LIMIT 100", [userId, row.id])).rows.map(publicApproval);
  const localJobs = (await db.query("SELECT * FROM hannah_workforce_local_jobs WHERE user_id = $1 AND task_id = $2 ORDER BY created_at DESC LIMIT 50", [userId, row.id])).rows.map((item) => publicJob(item));
  const artifacts = (await db.query("SELECT * FROM hannah_artifacts WHERE user_id = $1 AND task_id = $2 ORDER BY created_at DESC LIMIT 100", [userId, row.id])).rows.map(publicArtifact);
  const handoffs = (await db.query("SELECT * FROM hannah_task_handoffs WHERE user_id = $1 AND task_id = $2 ORDER BY created_at", [userId, row.id])).rows
    .map((item) => ({ id: item.id, fromBotId: item.from_bot_id, toBotId: item.to_bot_id, note: item.note || "", status: item.status, createdAt: Number(item.created_at) }));
  const events = (await db.query("SELECT * FROM hannah_workforce_events WHERE user_id = $1 AND task_id = $2 ORDER BY created_at, id LIMIT 500", [userId, row.id])).rows
    .map((item) => ({ id: item.id, kind: item.kind, severity: item.severity, botId: item.bot_id || null, computerId: item.computer_id || null, detail: parse(item.detail, null), createdAt: Number(item.created_at) }));
  const assistant = await pauseState(db, userId);
  // The model's raw answer held in a paused checkpoint isn't repeated here; its size is enough.
  const shownProgress = progress ? { ...progress, ...(progress.answer ? { answer: { model: progress.answer.model || null, provider: progress.answer.provider || null, chars: String(progress.answer.text || "").length } } : {}) } : null;
  return {
    task: publicTask({ ...row, result: progress?.answer ? JSON.stringify({ ...result, progress: shownProgress }) : row.result }),
    plan, children, progress: shownProgress, approvals, localJobs, artifacts, handoffs, events,
    controls: {
      pause: ["queued", "running", "waiting-approval"].includes(row.status),
      resume: row.status === "paused",
      stop: open,
      run: Boolean(row.bot_id) && ["queued", "paused", "blocked", "failed"].includes(row.status) && !assistant.paused,
    },
    assistant,
  };
}

function createTasksRouter() {
  const router = express.Router();

  router.get("/workforce/tasks", withAccount(async (req, res, db, account) => {
    const clauses = ["user_id = $1"];
    const params = [account.id];
    const push = (column, value) => { params.push(value); clauses.push(`${column} = $${params.length}`); };
    const status = clean(req.query.status, 30);
    if (status && TASK_STATUSES.has(status)) push("status", status);
    if (req.query.botId) push("bot_id", clean(req.query.botId, 80));
    if (req.query.parentId) push("parent_id", clean(req.query.parentId, 80));
    if (req.query.project) push("project", clean(req.query.project, 80));
    const { rows } = await db.query(`SELECT * FROM hannah_workforce_tasks WHERE ${clauses.join(" AND ")} ORDER BY updated_at DESC LIMIT 200`, params);
    const counts = {};
    for (const row of rows) counts[row.status] = (counts[row.status] || 0) + 1;
    res.json({ tasks: rows.map((row) => publicTask(row)), counts });
  }));

  router.post("/workforce/tasks", withAccount(async (req, res, db, account) => {
    const body = readBody(req);
    const title = clean(body.title, 160);
    const objective = cleanMultiline(body.objective, 8000);
    if (!title) throw fail(400, "Give the task a title.", "invalid");
    if (!objective) throw fail(400, "Describe the work to do.", "invalid");
    const bot = await assertBot(db, account.id, body.botId);
    let parent = null;
    if (body.parentId) {
      parent = await loadTask(db, account.id, body.parentId);
      if (FINAL.has(parent.status)) throw fail(409, "That parent task is already finished.", "parent-final");
      if (Number(parent.depth) >= MAX_DEPTH) throw fail(400, `Delegation is limited to ${MAX_DEPTH} levels.`, "depth-limit");
      const children = await db.query("SELECT COUNT(*) AS count FROM hannah_workforce_tasks WHERE user_id = $1 AND parent_id = $2", [account.id, parent.id]);
      if (Number(children.rows[0].count) >= MAX_CHILDREN) throw fail(400, `A task can delegate to ${MAX_CHILDREN} teammates at most.`, "fan-out-limit");
    }
    const dependsOn = asArray(body.dependsOn, 20);
    if (dependsOn.length) {
      const found = await db.query(`SELECT id FROM hannah_workforce_tasks WHERE user_id = $1 AND id IN (${dependsOn.map((_, index) => `$${index + 2}`).join(", ")})`, [account.id, ...dependsOn]);
      if (found.rows.length !== dependsOn.length) throw fail(400, "A dependency isn't one of your tasks.", "invalid-dependency");
    }
    await assertTaskAllowance(db, account.id, bot);
    const at = Date.now();
    const taskId = id("task");
    await insertTask(db, account.id, {
      id: taskId, parentId: parent?.id || null, botId: bot.id, teamId: bot.team_id || null, title, objective,
      depth: parent ? Number(parent.depth) + 1 : 0, dependsOn, inputs: asObject(body.inputs), deliverable: clean(body.deliverable, 1000),
      acceptance: clean(body.acceptance, 1000), deadline: body.deadline ? Number(new Date(body.deadline)) : null,
      priority: ["low", "normal", "high", "urgent"].includes(body.priority) ? body.priority : "normal", project: clean(body.project, 80),
    }, at);
    if (parent) {
      await db.query("INSERT INTO hannah_task_handoffs (user_id, id, task_id, from_bot_id, to_bot_id, note, status, created_at) VALUES ($1, $2, $3, $4, $5, $6, 'created', $7)",
        [account.id, id("hnd"), taskId, parent.bot_id || null, bot.id, clean(body.note, 500), at]);
    }
    await recordEvent(db, account.id, parent ? "task.delegated" : "task.created", { botId: bot.id, taskId, detail: { title, parentId: parent?.id || null, depth: parent ? Number(parent.depth) + 1 : 0 } });
    res.status(201).json({ task: publicTask((await db.query("SELECT * FROM hannah_workforce_tasks WHERE user_id = $1 AND id = $2", [account.id, taskId])).rows[0]) });
  }));

  /** Create one parent task and a bounded set of delegated steps in one transaction. */
  router.post("/workforce/tasks/plan", withAccount(async (req, res, db, account) => {
    const body = readBody(req);
    const title = clean(body.title, 160);
    const objective = cleanMultiline(body.objective, 8000);
    const steps = Array.isArray(body.steps) ? body.steps.slice(0, MAX_CHILDREN) : [];
    if (!title || !objective) throw fail(400, "A plan needs a title and an objective.", "invalid");
    if (!steps.length) throw fail(400, "Add at least one step.", "invalid");
    const at = Date.now();
    const rootId = id("task");
    const resolvedBots = [];
    for (const step of steps) resolvedBots.push(await assertBot(db, account.id, step.botId));
    // Check each teammate once for all of its steps, so a plan can't slip past a limit step by step.
    const perBot = new Map();
    for (const bot of resolvedBots) perBot.set(bot.id, { bot, count: (perBot.get(bot.id)?.count || 0) + 1 });
    for (const { bot, count } of perBot.values()) await assertTaskAllowance(db, account.id, bot, count);
    const plan = await db.transaction(async (query) => {
      await insertTask(query, account.id, { id: rootId, botId: null, title, objective, depth: 0, dependsOn: [], priority: "normal" }, at);
      const created = [];
      for (const [index, step] of steps.entries()) {
        const bot = resolvedBots[index];
        const stepId = id("task");
        const dependencies = asArray(step.dependsOn, 8).map((depIndex) => created[Number(depIndex)]?.id).filter(Boolean);
        await insertTask(query, account.id, {
          id: stepId, parentId: rootId, botId: bot.id, teamId: bot.team_id || null, title: clean(step.title, 160) || `${bot.name} step`,
          objective: cleanMultiline(step.objective, 6000), depth: 1, dependsOn: dependencies, inputs: asObject(step.inputs),
          deliverable: clean(step.deliverable, 1000), acceptance: clean(step.acceptance, 1000), deadline: step.deadline ? Number(new Date(step.deadline)) : null,
          priority: ["low", "normal", "high", "urgent"].includes(step.priority) ? step.priority : "normal", project: clean(body.project, 80),
        }, at);
        await query("INSERT INTO hannah_task_handoffs (user_id, id, task_id, from_bot_id, to_bot_id, note, status, created_at) VALUES ($1, $2, $3, NULL, $4, $5, 'created', $6)", [account.id, id("hnd"), stepId, bot.id, "Delegated by a plan", at]);
        created.push({ id: stepId, botId: bot.id });
      }
      return created;
    });
    await recordEvent(db, account.id, "task.plan_created", { taskId: rootId, detail: { steps: plan.length } });
    const { rows } = await db.query("SELECT * FROM hannah_workforce_tasks WHERE user_id = $1 AND (id = $2 OR parent_id = $2) ORDER BY created_at", [account.id, rootId]);
    res.status(201).json({ task: publicTask(rows.find((row) => row.id === rootId)), children: rows.filter((row) => row.parent_id === rootId).map((row) => publicTask(row)) });
  }));

  router.get("/workforce/tasks/:id", withAccount(async (req, res, db, account) => {
    const row = await loadTask(db, account.id, req.params.id);
    const children = (await db.query("SELECT * FROM hannah_workforce_tasks WHERE user_id = $1 AND parent_id = $2 ORDER BY created_at", [account.id, row.id])).rows.map((item) => publicTask(item));
    const handoffs = (await db.query("SELECT * FROM hannah_task_handoffs WHERE user_id = $1 AND task_id = $2 ORDER BY created_at", [account.id, row.id])).rows.map((item) => ({ id: item.id, fromBotId: item.from_bot_id, toBotId: item.to_bot_id, note: item.note || "", status: item.status, createdAt: Number(item.created_at) }));
    const events = (await db.query("SELECT * FROM hannah_workforce_events WHERE user_id = $1 AND task_id = $2 ORDER BY created_at DESC LIMIT 100", [account.id, row.id])).rows.map((item) => ({ id: item.id, kind: item.kind, severity: item.severity, botId: item.bot_id, detail: parse(item.detail, null), createdAt: Number(item.created_at) }));
    res.json({ task: publicTask(row), children, handoffs, events });
  }));

  router.post("/workforce/tasks/:id/status", withAccount(async (req, res, db, account) => {
    const row = await loadTask(db, account.id, req.params.id);
    const body = readBody(req);
    const status = String(body.status || "");
    validateStatus(row.status, status);
    if (status === "completed" && !String(body.result || "").trim() && !parse(row.result, null)) throw fail(400, "A completed task needs a result. Say what was produced and where it is.", "result-required");
    const at = Date.now();
    // Without a new result the stored one is left alone in SQL, not rewritten from
    // this read: a running task saves its progress checkpoint concurrently, and an
    // older copy written back here would make a resume repeat a finished step.
    const result = body.result === undefined ? null : (typeof body.result === "string" ? { summary: cleanMultiline(body.result, 20_000) } : asObject(body.result));
    const startedAt = row.started_at === null || row.started_at === undefined ? (status === "running" ? at : null) : Number(row.started_at);
    const finishedAt = FINAL.has(status) ? at : null;
    // Compare-and-set on the status this request saw, so a run that moved on meanwhile isn't overwritten blindly.
    const changed = await db.query("UPDATE hannah_workforce_tasks SET status = $1, result = COALESCE($2, result), error = $3, updated_at = $4, started_at = $5, finished_at = $6 WHERE user_id = $7 AND id = $8 AND status = $9",
      [status, result ? JSON.stringify(result).slice(0, 100_000) : null, body.error ? clean(body.error, 2000) : null, at, startedAt, finishedAt, account.id, row.id, row.status]);
    if (!changed.rowCount) throw fail(409, "The task changed while you were deciding. Look at it again and retry.", "conflict");
    if (status === "cancelled") await releaseTask(db, account.id, row.id, at);
    const shown = result || parse(row.result, null);
    await recordEvent(db, account.id, `task.${status}`, { botId: row.bot_id, taskId: row.id, detail: { title: row.title, from: row.status, summary: shown?.summary ? clean(shown.summary, 300) : null } });
    res.json({ task: publicTask(await reloadTask(db, account.id, row.id)), note: statusNote(row.status, status, { live: runLive(row) }) });
  }));

  /** Stop a task: cancel it with a reason. A running task stops at its next checkpoint. */
  router.post("/workforce/tasks/:id/stop", withAccount(async (req, res, db, account) => {
    const row = await loadTask(db, account.id, req.params.id);
    if (FINAL.has(row.status)) throw fail(409, `That task is already ${row.status}.`, "finished");
    const reason = clean(readBody(req).reason, 500);
    const at = Date.now();
    const changed = await db.query("UPDATE hannah_workforce_tasks SET status = 'cancelled', error = $1, updated_at = $2, finished_at = $2 WHERE user_id = $3 AND id = $4 AND status = $5",
      [reason ? `Stopped: ${reason}` : "Stopped by you.", at, account.id, row.id, row.status]);
    if (!changed.rowCount) throw fail(409, "The task changed while you were deciding. Look at it again and retry.", "conflict");
    const released = await releaseTask(db, account.id, row.id, at);
    await recordEvent(db, account.id, "task.stopped", { botId: row.bot_id, taskId: row.id, severity: "medium", detail: { title: row.title, from: row.status, reason: reason || null, ...released } });
    res.json({ task: publicTask(await reloadTask(db, account.id, row.id)), note: statusNote(row.status, "cancelled"), released });
  }));

  /**
   * Everything recorded about one task, for the inspect view: the task, its
   * plan (skill steps with their state, or a plan's child tasks), the progress
   * checkpoint, approvals, desktop jobs, artifacts and the full event log.
   */
  router.get("/workforce/tasks/:id/inspect", withAccount(async (req, res, db, account) => {
    const row = await loadTask(db, account.id, req.params.id);
    res.json(await inspectTask(db, account.id, row));
  }));

  router.post("/workforce/tasks/:id/delegate", withAccount(async (req, res, db, account) => {
    const parent = await loadTask(db, account.id, req.params.id);
    if (FINAL.has(parent.status)) throw fail(409, "That task is finished.", "parent-final");
    const body = readBody(req);
    if (Number(parent.depth) >= MAX_DEPTH) throw fail(400, `Delegation is limited to ${MAX_DEPTH} levels.`, "depth-limit");
    const bot = await assertBot(db, account.id, body.botId);
    await assertTaskAllowance(db, account.id, bot);
    const at = Date.now();
    const taskId = id("task");
    await insertTask(db, account.id, {
      id: taskId, parentId: parent.id, botId: bot.id, teamId: bot.team_id || null, title: clean(body.title, 160) || `${bot.name}: ${parent.title}`,
      objective: cleanMultiline(body.objective, 8000) || parent.objective, depth: Number(parent.depth) + 1, dependsOn: asArray(body.dependsOn, 10),
      inputs: asObject(body.inputs), deliverable: clean(body.deliverable, 1000), acceptance: clean(body.acceptance, 1000),
      deadline: body.deadline ? Number(new Date(body.deadline)) : null, priority: parent.priority, project: parent.project,
    }, at);
    await db.query("INSERT INTO hannah_task_handoffs (user_id, id, task_id, from_bot_id, to_bot_id, note, status, created_at) VALUES ($1, $2, $3, $4, $5, $6, 'delegated', $7)",
      [account.id, id("hnd"), taskId, parent.bot_id || null, bot.id, clean(body.note, 500), at]);
    await recordEvent(db, account.id, "task.delegated", { botId: bot.id, taskId, detail: { parentId: parent.id, title: clean(body.title, 160) } });
    res.status(201).json({ task: publicTask((await db.query("SELECT * FROM hannah_workforce_tasks WHERE user_id = $1 AND id = $2", [account.id, taskId])).rows[0]) });
  }));

  router.post("/workforce/tasks/:id/handoff", withAccount(async (req, res, db, account) => {
    const row = await loadTask(db, account.id, req.params.id);
    if (FINAL.has(row.status)) throw fail(409, "That task is finished.", "task-final");
    const body = readBody(req);
    const bot = await assertBot(db, account.id, body.botId);
    if (bot.id === row.bot_id) throw fail(400, "That teammate already has this task.", "invalid");
    const at = Date.now();
    await db.query("UPDATE hannah_workforce_tasks SET bot_id = $1, team_id = $2, status = 'queued', updated_at = $3 WHERE user_id = $4 AND id = $5", [bot.id, bot.team_id || null, at, account.id, row.id]);
    await db.query("INSERT INTO hannah_task_handoffs (user_id, id, task_id, from_bot_id, to_bot_id, note, status, created_at) VALUES ($1, $2, $3, $4, $5, $6, 'handed-off', $7)",
      [account.id, id("hnd"), row.id, row.bot_id || null, bot.id, clean(body.note, 500), at]);
    await recordEvent(db, account.id, "task.handed_off", { botId: bot.id, taskId: row.id, detail: { from: row.bot_id, to: bot.id } });
    res.json({ task: publicTask((await db.query("SELECT * FROM hannah_workforce_tasks WHERE user_id = $1 AND id = $2", [account.id, row.id])).rows[0]) });
  }));

  router.post("/workforce/tasks/:id/verify", withAccount(async (req, res, db, account) => {
    const row = await loadTask(db, account.id, req.params.id);
    if (row.status !== "completed") throw fail(409, "Only a completed task can be verified.", "not-completed");
    const body = readBody(req);
    const reviewer = await assertBot(db, account.id, body.reviewerBotId);
    if (reviewer.id === row.bot_id) throw fail(400, "The teammate that did the work can't verify it. Choose a different teammate.", "self-verify");
    const verdict = String(body.verdict || "");
    if (!["pass", "fail"].includes(verdict)) throw fail(400, "verdict must be pass or fail.", "invalid");
    const result = parse(row.result, {}) || {};
    const verification = {
      verdict, reviewerBotId: reviewer.id, reviewerName: reviewer.name, checks: asArray(body.checks, 20), notes: cleanMultiline(body.notes, 3000),
      evidence: asArray(body.evidence, 20), at: Date.now(),
    };
    const next = { ...result, verification };
    await db.query("UPDATE hannah_workforce_tasks SET result = $1, status = $2, updated_at = $3 WHERE user_id = $4 AND id = $5",
      [JSON.stringify(next).slice(0, 100_000), verdict === "fail" ? "failed" : row.status, Date.now(), account.id, row.id]);
    await recordEvent(db, account.id, `task.verification_${verdict}`, { botId: reviewer.id, taskId: row.id, detail: { notes: verification.notes.slice(0, 300) } });
    res.json({ task: publicTask((await db.query("SELECT * FROM hannah_workforce_tasks WHERE user_id = $1 AND id = $2", [account.id, row.id])).rows[0]) });
  }));

  router.post("/workforce/tasks/:id/run", withAccount(async (req, res, db, account) => {
    const row = await loadTask(db, account.id, req.params.id);
    if (["completed", "cancelled"].includes(row.status)) throw fail(409, "That task is already finished.", "finished");
    if (row.status === "running") throw fail(409, "That task is already running.", "already-running");
    if (row.status === "waiting-approval") throw fail(409, "That task is waiting for an approval. Decide it in Actions first.", "waiting-approval");
    await db.query("UPDATE hannah_workforce_tasks SET status = 'queued', error = NULL, updated_at = $1 WHERE user_id = $2 AND id = $3", [Date.now(), account.id, row.id]);
    const { runTask } = require("./runner");
    const outcome = await runTask(db, account.id, row.id);
    const status = outcome.task?.status;
    if (outcome.skipped === "run-active") {
      res.json({ task: publicTask(outcome.task), outcome: { skipped: "run-active" }, note: "The previous run is still finishing its current step. It carries on from there; no second run was started." });
      return;
    }
    res.json({
      task: publicTask(outcome.task),
      outcome: outcome.outcome || (outcome.skipped ? { skipped: outcome.skipped } : null),
      note: outcome.task?.error
        || (status === "waiting-approval" ? "The run stopped at an approval. Decide it in Actions, then run the task again." : null)
        || (status === "paused" ? "Paused at a checkpoint. Resume to continue from where it stopped." : null)
        || (status === "cancelled" ? "Stopped. Nothing more runs for this task." : null),
    });
  }));

  return router;
}

module.exports = { FINAL, MAX_CHILDREN, MAX_DEPTH, TRANSITIONS, createTasksRouter, insertTask, inspectTask, loadTask, publicTask, releaseTask };
