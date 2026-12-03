/**
 * Task takeover and the account-level assistant pause, end to end: real HTTP,
 * the real account database and the real runner. The stand-ins are the model
 * call (runner.complete is replaced by a controllable fake, so a test can act
 * while a run is "inside" the model) and a database wrapper that changes a
 * task's status at a chosen checkpoint, which is how a pause or stop lands
 * between two skill steps. Skill steps are real file writes in a workspace.
 *
 * Postgres runs the same suite through workforce.takeover.pglite.test.js.
 */
const assert = require("node:assert/strict");
const fsp = require("node:fs/promises");
const path = require("node:path");
const { once } = require("node:events");
const { test, before, after } = require("node:test");

process.env.NODE_ENV = "test";
process.env.HANNAH_API_TOKEN = "takeover-test-token-0123456789-abcdefghijkl";
process.env.DATABASE_URL = process.env.HANNAH_TEST_DB === "pglite" ? "postgres://pglite.local/hannah" : "sqlite::memory:";
process.env.HANNAH_VAULT_KEY = "f".repeat(64);
process.env.CRON_SECRET = "takeover-cron-secret-0123456789";
process.env.WORKFORCE_WORKER = "off";

const realFetch = globalThis.fetch;
let server;
let baseUrl;
let db;
let runner;
let realComplete;
const state = {};

const ANSWER = JSON.stringify({
  summary: "Wrote the report.",
  findings: ["The report is saved."],
  deliverables: [{ name: "takeover-report.md", type: "text/markdown", content: "# Report\n\nProduced by the fake model." }],
  memory: [{ kind: "worklog", content: "Takeover test wrote a report." }],
  nextSteps: [],
});

before(async () => {
  if (process.env.HANNAH_TEST_DB === "pglite") await require("./db").useDatabase(await require("./db/pglite-adapter").createPgliteAdapter());
  db = await require("./db").getDatabase();
  const app = require("./index");
  runner = require("./workforce/runner");
  realComplete = runner.complete;
  server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  baseUrl = `http://127.0.0.1:${server.address().port}`;
});

after(async () => {
  if (runner) runner.complete = realComplete;
  server?.close();
  await require("./db").resetDatabase();
});

async function signUp(email) {
  const response = await realFetch(`${baseUrl}/api/account/register`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password: "correct horse battery" }),
  });
  assert.equal(response.status, 200, await response.clone().text());
  const cookie = response.headers.get("set-cookie").split(";")[0];
  const row = (await db.query("SELECT id FROM hannah_users WHERE email = $1", [email])).rows[0];
  return { id: row.id, cookie };
}

function client(cookie) {
  const call = async (method, route, body) => {
    const response = await realFetch(`${baseUrl}/api${route}`, {
      method,
      headers: { "Content-Type": "application/json", ...(cookie ? { Cookie: cookie } : {}) },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const text = await response.text();
    let parsed;
    try { parsed = JSON.parse(text); } catch { parsed = text; }
    return { status: response.status, body: parsed };
  };
  return { get: (route) => call("GET", route), post: (route, body) => call("POST", route, body ?? {}), put: (route, body) => call("PUT", route, body ?? {}) };
}

/** A fake model whose answer is held until the test releases it. */
function holdModel(text = ANSWER) {
  let release;
  let entered;
  const enteredPromise = new Promise((resolve) => { entered = resolve; });
  const gate = new Promise((resolve) => { release = resolve; });
  const counter = { calls: 0 };
  runner.complete = async () => {
    counter.calls += 1;
    entered();
    await gate;
    return { ok: true, text, model: "fake-model", provider: "Fake", keySource: "account" };
  };
  return { entered: enteredPromise, release: () => release(), counter };
}

/** A fake model that answers at once and counts calls. */
function instantModel(text = ANSWER) {
  const counter = { calls: 0 };
  runner.complete = async () => { counter.calls += 1; return { ok: true, text, model: "fake-model", provider: "Fake", keySource: "account" }; };
  return counter;
}

/** The real database, except that at the Nth runner checkpoint the task's status is changed first. */
function statusAtCheckpoint(taskId, n, status) {
  let seen = 0;
  const wrapped = Object.create(db);
  wrapped.query = async (sql, params) => {
    if (String(sql).startsWith("SELECT t.status AS status")) {
      seen += 1;
      if (seen === n) await db.query("UPDATE hannah_workforce_tasks SET status = $1, updated_at = $2 WHERE id = $3", [status, Date.now(), taskId]);
    }
    return db.query(sql, params);
  };
  return wrapped;
}

const taskRow = async (taskId) => (await db.query("SELECT * FROM hannah_workforce_tasks WHERE id = $1", [taskId])).rows[0];
const eventsOf = async (taskId, kind) => (await db.query("SELECT * FROM hannah_workforce_events WHERE task_id = $1 AND kind = $2", [taskId, kind])).rows;
const artifactsOf = async (taskId) => (await db.query("SELECT * FROM hannah_artifacts WHERE task_id = $1", [taskId])).rows;

async function newTask(title, extra = {}) {
  const created = await state.alice.post("/workforce/tasks", { botId: state.bot.id, title, objective: `Do: ${title}`, ...extra });
  assert.equal(created.status, 201, JSON.stringify(created.body));
  return created.body.task;
}

async function makeSkill(name, steps, permissions) {
  const created = await state.alice.post("/workforce/skills", {
    name, description: `${name} for the takeover tests.`, whenToUse: "In tests.", inputs: [], permissions, safety: [], steps,
  });
  assert.equal(created.status, 201, JSON.stringify(created.body));
  const skillId = created.body.skill.id;
  assert.equal((await state.alice.post(`/workforce/skills/${skillId}/test`, { inputs: {} })).status, 200);
  const approved = await state.alice.post(`/workforce/skills/${skillId}/status`, { status: "approved" });
  assert.equal(approved.status, 200, JSON.stringify(approved.body));
  return skillId;
}

async function workspaceFile(name) {
  const { ensureWorkspace } = require("./workforce/computers");
  const computer = (await db.query("SELECT * FROM hannah_computers WHERE id = $1", [state.computer.id])).rows[0];
  return path.join(await ensureWorkspace(computer), name);
}

test("setup: two accounts, an active teammate with a cloud computer", async () => {
  const alice = await signUp("takeover-alice@example.com");
  const bob = await signUp("takeover-bob@example.com");
  state.alice = client(alice.cookie);
  state.bob = client(bob.cookie);
  state.aliceId = alice.id;
  const bot = await state.alice.post("/workforce/bots", { templateId: "research-analyst", name: "Runner" });
  assert.equal(bot.status, 201, JSON.stringify(bot.body));
  state.bot = bot.body.bot;
  assert.equal((await state.alice.post(`/workforce/bots/${state.bot.id}/status`, { status: "active" })).status, 200);
  const computer = await state.alice.post("/workforce/computers", { name: "Takeover workspace", kind: "cloud" });
  assert.equal(computer.status, 201, JSON.stringify(computer.body));
  state.computer = computer.body.computer;
  // Scoped autonomy: medium-risk file writes run without asking, so the steps run back to back.
  await db.query("UPDATE hannah_bots SET computer_access = $1, autonomy = 'scoped' WHERE id = $2",
    [JSON.stringify({ enabled: true, computerIds: [state.computer.id] }), state.bot.id]);
});

test("the template list has the ten named agents, and the new ones claim no fake capability", async () => {
  const response = await state.alice.get("/workforce/templates");
  assert.equal(response.status, 200);
  const byId = new Map(response.body.templates.map((item) => [item.id, item]));
  for (const id of ["personal-assistant", "research-analyst", "software-engineer", "qa-engineer", "security-analyst",
    "browser-agent", "data-analyst", "communication", "project-manager", "system-management"]) {
    const template = byId.get(id);
    assert.ok(template, `missing template ${id}`);
    for (const key of ["name", "role", "avatar", "description", "personality", "instructions"]) assert.ok(typeof template[key] === "string" && template[key].length > 0, `${id}.${key}`);
    for (const key of ["responsibilities", "skills", "apps", "tools"]) assert.ok(Array.isArray(template[key]), `${id}.${key}`);
    assert.equal(template.autonomy, "approval", `${id} asks by default`);
  }
  assert.match(byId.get("browser-agent").instructions, /CAPTCHA/);
  assert.match(byId.get("browser-agent").instructions, /hand over to a person/i);
  assert.match(byId.get("communication").instructions, /drafts only/i);
  assert.match(byId.get("communication").instructions, /always needs your approval/i);
  const system = byId.get("system-management");
  assert.match(system.description, /desktop app/i);
  assert.match(system.description, /HANNAH OS/);
  assert.match(system.instructions, /never get administrator rights, root or a shell/i);
  assert.ok(!system.tools.includes("terminal") && !system.tools.includes("shell"), "no shell tool");
  // A template creates a real, draft teammate like any other.
  const made = await state.alice.post("/workforce/bots", { templateId: "system-management" });
  assert.equal(made.status, 201, JSON.stringify(made.body));
  assert.equal(made.body.bot.status, "draft");
  assert.equal(made.body.bot.computerAccess.enabled, false, "no computer is assigned until the person assigns one");
});

test("pausing a running model task stops before the answer is applied, and resuming doesn't call the model again", async () => {
  const task = await newTask("Pause me mid-run");
  const model = holdModel();
  const running = state.alice.post(`/workforce/tasks/${task.id}/run`);
  await model.entered;
  assert.equal((await taskRow(task.id)).status, "running");
  const paused = await state.alice.post(`/workforce/tasks/${task.id}/status`, { status: "paused" });
  assert.equal(paused.status, 200, JSON.stringify(paused.body));
  assert.match(paused.body.note, /step in progress finishes/);
  model.release();
  const ran = await running;
  assert.equal(ran.status, 200, JSON.stringify(ran.body));
  assert.equal(ran.body.task.status, "paused");
  assert.equal(ran.body.task.result.progress.stage, "answered");
  assert.equal((await artifactsOf(task.id)).length, 0, "nothing is saved from a paused answer yet");
  assert.equal((await eventsOf(task.id, "task.paused_at_checkpoint")).length, 1);

  const counter = instantModel();
  const resumed = await state.alice.post(`/workforce/tasks/${task.id}/status`, { status: "queued" });
  assert.equal(resumed.status, 200);
  const done = await state.alice.post(`/workforce/tasks/${task.id}/run`);
  assert.equal(done.body.task.status, "completed", JSON.stringify(done.body));
  assert.equal(counter.calls, 0, "the saved answer was applied without a second model call");
  assert.equal((await artifactsOf(task.id)).length, 1);
  assert.equal((await eventsOf(task.id, "task.resumed_from_checkpoint")).length, 1);
});

test("stopping a running model task discards the answer and releases what it held", async () => {
  const task = await newTask("Stop me mid-run");
  const model = holdModel();
  const running = state.alice.post(`/workforce/tasks/${task.id}/run`);
  await model.entered;
  const stopped = await state.alice.post(`/workforce/tasks/${task.id}/stop`, { reason: "Wrong brief" });
  assert.equal(stopped.status, 200, JSON.stringify(stopped.body));
  assert.equal(stopped.body.task.status, "cancelled");
  assert.equal(stopped.body.task.error, "Stopped: Wrong brief");
  model.release();
  const ran = await running;
  assert.equal(ran.body.task.status, "cancelled");
  assert.equal((await artifactsOf(task.id)).length, 0);
  const memory = await db.query("SELECT * FROM hannah_workforce_memory WHERE provenance = $1", [`task:${task.id}`]);
  assert.equal(memory.rows.length, 0, "no memory is written from a stopped run");
  assert.equal((await eventsOf(task.id, "task.stopped")).length, 1);
  assert.equal((await eventsOf(task.id, "task.cancelled_at_checkpoint")).length, 1);
  assert.equal((await state.alice.post(`/workforce/tasks/${task.id}/stop`, {})).status, 409, "a stopped task can't be stopped again");
  assert.equal((await state.alice.post(`/workforce/tasks/${task.id}/run`)).status, 409);
});

test("a skill run paused between steps resumes after its last completed step without replaying it", async () => {
  const skillId = await makeSkill("Three notes", [
    { id: "s1", action: "file.write", title: "First note", params: { path: "takeover/one.txt", content: "one" } },
    { id: "s2", action: "file.write", title: "Second note", params: { path: "takeover/two.txt", content: "two" } },
    { id: "s3", action: "file.write", title: "Third note", params: { path: "takeover/three.txt", content: "three" } },
  ], ["file.write"]);
  const task = await newTask("Write three notes", { inputs: { skillId } });
  // Checkpoint 2 is the one before step 2: the pause lands after step 1 finished.
  const outcome = await runner.runTask(statusAtCheckpoint(task.id, 2, "paused"), state.aliceId, task.id);
  assert.equal(outcome.task.status, "paused");
  assert.deepEqual(JSON.parse(outcome.task.result).progress.completed, ["s1"]);
  assert.equal(await fsp.readFile(await workspaceFile("takeover/one.txt"), "utf8"), "one");
  await assert.rejects(fsp.stat(await workspaceFile("takeover/two.txt")), "step 2 never ran");
  assert.equal((await eventsOf(task.id, "task.paused_at_checkpoint")).length, 1);

  // If step 1 ran again on resume it would overwrite this.
  await fsp.writeFile(await workspaceFile("takeover/one.txt"), "kept by the person", "utf8");
  assert.equal((await state.alice.post(`/workforce/tasks/${task.id}/status`, { status: "queued" })).status, 200);
  const done = await state.alice.post(`/workforce/tasks/${task.id}/run`);
  assert.equal(done.body.task.status, "completed", JSON.stringify(done.body));
  assert.equal(await fsp.readFile(await workspaceFile("takeover/one.txt"), "utf8"), "kept by the person");
  assert.equal(await fsp.readFile(await workspaceFile("takeover/three.txt"), "utf8"), "three");
  const ran = (await eventsOf(task.id, "skill.step_ran")).map((row) => JSON.parse(row.detail).step).sort();
  assert.deepEqual(ran, [1, 2, 3], "each step ran exactly once across both runs");
});

test("a skill run stopped between steps ends its session and runs nothing more", async () => {
  const skillId = await makeSkill("Two notes", [
    { id: "a1", action: "file.write", title: "Note A", params: { path: "takeover/a.txt", content: "a" } },
    { id: "a2", action: "file.write", title: "Note B", params: { path: "takeover/b.txt", content: "b" } },
  ], ["file.write"]);
  const task = await newTask("Write two notes", { inputs: { skillId } });
  const outcome = await runner.runTask(statusAtCheckpoint(task.id, 2, "cancelled"), state.aliceId, task.id);
  assert.equal(outcome.task.status, "cancelled");
  assert.equal(outcome.outcome.status, "cancelled");
  await assert.rejects(fsp.stat(await workspaceFile("takeover/b.txt")));
  const sessions = await db.query("SELECT status FROM hannah_computer_sessions WHERE task_id = $1", [task.id]);
  assert.ok(sessions.rows.length >= 1 && sessions.rows.every((row) => row.status === "ended"));
  assert.equal((await eventsOf(task.id, "task.cancelled_at_checkpoint")).length, 1);
});

test("an irreversible step that was in progress when a run died is never run again", async () => {
  const skillId = await makeSkill("Download then note", [
    { id: "d1", action: "file.write", title: "Prepare", params: { path: "takeover/prep.txt", content: "prep" } },
    { id: "d2", action: "browser.download", title: "Download the statement", params: { selector: "#download" } },
    { id: "d3", action: "file.write", title: "Record it", params: { path: "takeover/after.txt", content: "after" } },
  ], ["file.write", "browser.download"]);
  const task = await newTask("Download once", { inputs: { skillId } });
  // The state a crash mid-download leaves: step 1 done, step 2 marked in flight.
  await db.query("UPDATE hannah_workforce_tasks SET result = $1 WHERE id = $2", [JSON.stringify({
    progress: { completed: ["d1"], extracts: [], outputs: [], inFlight: { stepId: "d2", index: 1, action: "browser.download", at: Date.now() } },
  }), task.id]);
  const first = await state.alice.post(`/workforce/tasks/${task.id}/run`);
  assert.equal(first.body.task.status, "waiting-approval", JSON.stringify(first.body));
  const pending = (await state.alice.get("/workforce/approvals?status=pending")).body.approvals.filter((item) => item.taskId === task.id);
  assert.equal(pending.length, 1);
  assert.match(pending[0].title, /Check whether step 2/);
  assert.equal(pending[0].payload.reversible, false);
  assert.equal((await state.alice.post(`/workforce/approvals/${pending[0].id}/decide`, { decision: "allow" })).status, 200);

  const done = await state.alice.post(`/workforce/tasks/${task.id}/run`);
  // The download was not attempted (this server has no browser for it): it was marked done and the run moved on.
  assert.equal(done.body.task.status, "completed", JSON.stringify(done.body));
  assert.equal(await fsp.readFile(await workspaceFile("takeover/after.txt"), "utf8"), "after");
  const confirmed = await eventsOf(task.id, "skill.step_confirmed");
  assert.equal(confirmed.length, 1);
  assert.equal(JSON.parse(confirmed[0].detail).reRun, false);
  const ranSteps = (await eventsOf(task.id, "skill.step_ran")).map((row) => JSON.parse(row.detail).step);
  assert.ok(!ranSteps.includes(2), "the irreversible step never ran");
});

test("pause then resume inside one model step: no second runner starts and the model is asked once", async () => {
  const task = await newTask("Pause and resume mid-step");
  const model = holdModel();
  const running = state.alice.post(`/workforce/tasks/${task.id}/run`);
  await model.entered;
  assert.ok((await taskRow(task.id)).run_token, "the run holds a token");
  assert.equal((await state.alice.post(`/workforce/tasks/${task.id}/status`, { status: "paused" })).status, 200);
  const resumed = await state.alice.post(`/workforce/tasks/${task.id}/status`, { status: "queued" });
  assert.equal(resumed.status, 200, JSON.stringify(resumed.body));
  assert.match(resumed.body.note, /still finishing/);
  // A runner tick and a manual run both find the first run still holding the task.
  const tick = await runner.runQueuedTasks(db, { userId: state.aliceId });
  const mine = tick.find((item) => item.id === task.id);
  assert.ok(mine, "the tick saw the queued task");
  assert.equal(mine.status, "queued", "the tick didn't start a second run");
  const manual = await state.alice.post(`/workforce/tasks/${task.id}/run`);
  assert.equal(manual.status, 200, JSON.stringify(manual.body));
  assert.equal(manual.body.outcome.skipped, "run-active");
  assert.equal(model.counter.calls, 1, "the model was asked once");
  model.release();
  const ran = await running;
  assert.equal(ran.body.task.status, "completed", JSON.stringify(ran.body));
  assert.equal(model.counter.calls, 1, "still once after the first run carried on");
  assert.equal((await artifactsOf(task.id)).length, 1, "the deliverable was saved once");
  assert.equal((await eventsOf(task.id, "task.resumed_in_place")).length, 1);
  assert.equal((await eventsOf(task.id, "task.completed")).length, 1);
  const row = await taskRow(task.id);
  assert.equal(row.run_token, null, "the token is released when the run returns");
});

test("pause then resume inside one skill step: the step runs once and the first run carries on", async () => {
  const skillId = await makeSkill("Race notes", [
    { id: "r1", action: "file.write", title: "Race one", params: { path: "takeover/race-one.txt", content: "one" } },
    { id: "r2", action: "file.write", title: "Race two", params: { path: "takeover/race-two.txt", content: "two" } },
  ], ["file.write"]);
  const task = await newTask("Race two notes", { inputs: { skillId } });
  // Hold the first run just before it records step 1 as completed: the step's
  // effect has happened but no checkpoint has seen it yet ("inside the step").
  let release;
  let entered;
  const inside = new Promise((resolve) => { entered = resolve; });
  const gate = new Promise((resolve) => { release = resolve; });
  let held = false;
  const wrapped = Object.create(db);
  wrapped.query = async (sql, params) => {
    if (!held && String(sql).startsWith("UPDATE hannah_workforce_tasks SET result = $1") && String(params?.[0] || "").includes('"completed":["r1"]')) {
      held = true;
      entered();
      await gate;
    }
    return db.query(sql, params);
  };
  const first = runner.runTask(wrapped, state.aliceId, task.id);
  await inside;
  assert.equal((await state.alice.post(`/workforce/tasks/${task.id}/status`, { status: "paused" })).status, 200);
  assert.equal((await state.alice.post(`/workforce/tasks/${task.id}/status`, { status: "queued" })).status, 200);
  // A tick while the first run is inside step 1: it must not start a second run.
  const tick = await runner.runQueuedTasks(db, { userId: state.aliceId });
  assert.equal(tick.find((item) => item.id === task.id)?.status, "queued");
  // The person overwrites step 1's file; a second run of step 1 would put "one" back.
  await fsp.writeFile(await workspaceFile("takeover/race-one.txt"), "kept by the person", "utf8");
  release();
  const outcome = await first;
  assert.equal(outcome.task.status, "completed", JSON.stringify(outcome.task));
  assert.equal(await fsp.readFile(await workspaceFile("takeover/race-one.txt"), "utf8"), "kept by the person");
  assert.equal(await fsp.readFile(await workspaceFile("takeover/race-two.txt"), "utf8"), "two");
  const ran = (await eventsOf(task.id, "skill.step_ran")).map((row) => JSON.parse(row.detail).step).sort();
  assert.deepEqual(ran, [1, 2], "each step ran exactly once");
  // A later tick finds nothing to do for it.
  await runner.runQueuedTasks(db, { userId: state.aliceId });
  assert.deepEqual((await eventsOf(task.id, "skill.step_ran")).length, 2);
});

test("a run token not seen for the stale interval no longer blocks a new claim", async () => {
  const task = await newTask("Claimed by a run that died");
  // What a crashed server leaves: queued again, an old token, last seen long ago.
  await db.query("UPDATE hannah_workforce_tasks SET run_token = 'run_dead', run_seen_at = $1 WHERE id = $2", [Date.now() - 60 * 60_000, task.id]);
  const counter = instantModel();
  const done = await state.alice.post(`/workforce/tasks/${task.id}/run`);
  assert.equal(done.body.task.status, "completed", JSON.stringify(done.body));
  assert.equal(counter.calls, 1);
  // And a fresh token does block it.
  const other = await newTask("Claimed by a live run");
  await db.query("UPDATE hannah_workforce_tasks SET run_token = 'run_live', run_seen_at = $1 WHERE id = $2", [Date.now(), other.id]);
  const blocked = await state.alice.post(`/workforce/tasks/${other.id}/run`);
  assert.equal(blocked.body.outcome.skipped, "run-active");
  assert.equal(counter.calls, 1);
  await db.query("UPDATE hannah_workforce_tasks SET run_token = NULL, run_seen_at = NULL, status = 'cancelled' WHERE id = $1", [other.id]);
});

test("inspect shows steps, checkpoint, approvals, artifacts and events, and only to the owner", async () => {
  const task = await newTask("Inspect me");
  instantModel();
  await state.alice.post(`/workforce/tasks/${task.id}/run`);
  const view = await state.alice.get(`/workforce/tasks/${task.id}/inspect`);
  assert.equal(view.status, 200, JSON.stringify(view.body));
  assert.equal(view.body.task.id, task.id);
  assert.equal(view.body.plan.kind, "model");
  assert.deepEqual(view.body.plan.steps.map((step) => step.state), ["completed", "completed"]);
  assert.equal(view.body.artifacts.length, 1);
  assert.ok(view.body.events.some((event) => event.kind === "task.completed"));
  assert.ok(Array.isArray(view.body.approvals));
  assert.ok(Array.isArray(view.body.localJobs));
  assert.equal(view.body.controls.stop, false);

  const skillTask = (await db.query("SELECT id FROM hannah_workforce_tasks WHERE user_id = $1 AND title = 'Write three notes'", [state.aliceId])).rows[0];
  const skillView = await state.alice.get(`/workforce/tasks/${skillTask.id}/inspect`);
  assert.equal(skillView.body.plan.kind, "skill");
  assert.deepEqual(skillView.body.plan.steps.map((step) => step.state), ["completed", "completed", "completed"]);
  assert.deepEqual(skillView.body.task.result.completedSteps, ["s1", "s2", "s3"]);
  // Another account sees none of it.
  assert.equal((await state.bob.get(`/workforce/tasks/${task.id}/inspect`)).status, 404);
  assert.equal((await state.bob.post(`/workforce/tasks/${task.id}/stop`, {})).status, 404);
  assert.equal((await state.bob.post(`/workforce/tasks/${task.id}/status`, { status: "paused" })).status, 404);
});

test("the account pause holds the runner, routines, suggestions and desktop jobs until an explicit resume", async () => {
  assert.deepEqual((await state.alice.get("/workforce/pause")).body.paused, false);

  // A run in progress stops at its next checkpoint when the account is paused.
  const midRun = await newTask("Running when everything pauses");
  const model = holdModel();
  const running = state.alice.post(`/workforce/tasks/${midRun.id}/run`);
  await model.entered;
  const paused = await state.alice.post("/workforce/pause", { paused: true, reason: "Reviewing what they do" });
  assert.equal(paused.status, 200, JSON.stringify(paused.body));
  assert.equal(paused.body.paused, true);
  assert.equal(paused.body.reason, "Reviewing what they do");
  assert.ok(paused.body.since > 0);
  assert.equal(paused.body.tasksPaused, 1);
  assert.equal(typeof paused.body.tasksWaitingApproval, "number", "tasks left waiting for an approval are counted");
  model.release();
  const stoppedRun = await running;
  assert.equal(stoppedRun.body.task.status, "paused");
  assert.equal((await artifactsOf(midRun.id)).length, 0);
  const audit = await db.query("SELECT * FROM hannah_workforce_events WHERE user_id = $1 AND kind = 'assistant.paused'", [state.aliceId]);
  assert.equal(audit.rows.length, 1);

  // The runner refuses to start: the task stays queued with a note.
  const counter = instantModel();
  const held = await newTask("Held while paused");
  const run = await state.alice.post(`/workforce/tasks/${held.id}/run`);
  assert.equal(run.status, 200);
  assert.equal(run.body.task.status, "queued");
  assert.match(run.body.note, /paused/);
  const { tick } = require("./workforce/routines");
  const ticked = await tick({ onlyUserId: state.aliceId });
  assert.ok(!ticked.processed.some((item) => item.id === held.id), "the worker skipped the paused account");
  assert.equal(counter.calls, 0, "no model call while paused");
  assert.equal((await taskRow(held.id)).status, "queued");

  // Routines don't fire.
  const routine = await state.alice.post("/workforce/routines", {
    name: "Paused routine", description: "Should not fire.", botId: state.bot.id, mode: "schedule", status: "active", trigger: { type: "cron", cron: "*/5 * * * *" },
  });
  assert.equal(routine.status, 201, JSON.stringify(routine.body));
  await db.query("UPDATE hannah_routines SET next_run_at = $1 WHERE id = $2", [Date.now() - 1000, routine.body.routine.id]);
  await tick({ onlyUserId: state.aliceId });
  const runs = await db.query("SELECT * FROM hannah_routine_runs WHERE routine_id = $1", [routine.body.routine.id]);
  assert.equal(runs.rows.length, 0);
  const skipped = await db.query("SELECT * FROM hannah_workforce_events WHERE user_id = $1 AND kind = 'routine.skipped_paused'", [state.aliceId]);
  assert.ok(skipped.rows.length >= 1);
  const manual = await state.alice.post(`/workforce/routines/${routine.body.routine.id}/run`);
  assert.equal(manual.status, 409);
  assert.equal(manual.body.reason, "assistant-paused");

  // Proactive suggestions aren't created.
  await state.alice.put("/workforce/proactive/settings", { enabled: true, categories: ["tasks"], maxPerDay: 5, timezone: "UTC", quietHours: { start: "00:00", end: "00:00" } });
  await newTask("Overdue while paused", { deadline: new Date(Date.now() - 3600_000).toISOString() });
  const scan = await state.alice.post("/workforce/proactive/scan", { force: true });
  assert.equal(scan.status, 200, JSON.stringify(scan.body));
  assert.equal(scan.body.skipped, "assistant-paused");
  assert.equal(scan.body.offers.length, 0);

  // Desktop jobs can be queued by the person, but none is handed out.
  const local = await state.alice.post("/workforce/computers", { name: "My laptop", kind: "local" });
  assert.equal(local.status, 201, JSON.stringify(local.body));
  await db.query("UPDATE hannah_bots SET computer_access = $1 WHERE id = $2", [JSON.stringify({ enabled: true, computerIds: [state.computer.id, local.body.computer.id] }), state.bot.id]);
  const queued = await state.alice.post(`/workforce/tasks/${held.id}/local-jobs`, { computerId: local.body.computer.id, kind: "notify", input: { title: "Hello" } });
  assert.equal(queued.status, 201, JSON.stringify(queued.body));
  const queue = await state.alice.get("/workforce/local-jobs");
  assert.equal(queue.body.paused, true);
  assert.equal(queue.body.jobs.length, 0);
  const claim = await state.alice.post(`/workforce/local-jobs/${queued.body.job.id}/claim`, { deviceId: "device-takeover-1", deviceName: "Laptop" });
  assert.equal(claim.status, 409);
  assert.equal(claim.body.reason, "assistant-paused");

  // Another account isn't affected.
  assert.equal((await state.bob.get("/workforce/pause")).body.paused, false);

  // Resume is explicit; paused tasks stay paused, held work runs again.
  const resumed = await state.alice.post("/workforce/pause", { paused: false });
  assert.equal(resumed.status, 200);
  assert.equal(resumed.body.paused, false);
  assert.equal((await db.query("SELECT * FROM hannah_workforce_events WHERE user_id = $1 AND kind = 'assistant.resumed'", [state.aliceId])).rows.length, 1);
  assert.equal((await taskRow(midRun.id)).status, "paused", "a paused task waits for its own resume");
  // Its checkpoint is visible in the inspect view, with the held answer summarised rather than repeated.
  const pausedView = await state.alice.get(`/workforce/tasks/${midRun.id}/inspect`);
  assert.equal(pausedView.body.progress.stage, "answered");
  assert.equal(typeof pausedView.body.progress.answer.chars, "number");
  assert.equal(pausedView.body.progress.answer.text, undefined);
  assert.deepEqual(pausedView.body.plan.steps.map((step) => step.state), ["completed", "next"]);
  assert.equal(pausedView.body.controls.resume, true);
  assert.ok(pausedView.body.events.some((event) => event.kind === "task.paused_at_checkpoint"));
  assert.equal((await state.alice.get("/workforce/local-jobs")).body.jobs.length, 1);
  const after = await state.alice.post(`/workforce/tasks/${held.id}/run`);
  assert.equal(after.body.task.status, "completed", JSON.stringify(after.body));

  // Stopping a task cancels its desktop job that hadn't started.
  const stopped = await state.alice.post(`/workforce/tasks/${held.id}/stop`, {});
  assert.equal(stopped.status, 409, "a completed task can't be stopped");
  const other = await newTask("Has a desktop job");
  const job = await state.alice.post(`/workforce/tasks/${other.id}/local-jobs`, { computerId: local.body.computer.id, kind: "notify", input: { title: "Hi" } });
  const stopOther = await state.alice.post(`/workforce/tasks/${other.id}/stop`, { reason: "Not needed" });
  assert.equal(stopOther.status, 200);
  assert.equal(stopOther.body.released.localJobsCancelled, 1);
  assert.equal((await db.query("SELECT status FROM hannah_workforce_local_jobs WHERE id = $1", [job.body.job.id])).rows[0].status, "cancelled");
});

test("pause and resume validate their input", async () => {
  assert.equal((await state.alice.post("/workforce/pause", { paused: "yes" })).status, 400);
  assert.equal((await realFetch(`${baseUrl}/api/workforce/pause`)).status, 401);
});
