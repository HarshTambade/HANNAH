"use strict";

// Installing a robot package on a robot, and the revocation list
// (robotics/robot_package_install.js), on the real schema with a stand-in
// robot registry. The robot side is the real Robot OS dispatcher
// (robot-os/src), run per command by test-fixtures/robot_os_dispatch.py: it
// checks the command's HMAC, verifies the Node-signed package with Ed25519
// against the key pinned on the robot, checks the revocation list and stores
// the files. Nothing runs package code, and no physical robot is involved.
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawnSync } = require("node:child_process");
const test = require("node:test");

const { testDatabase } = require("./test-fixtures/trust-db");
const packages = require("./robotics/packages");
const { createRobotOps } = require("./robotics/robotops");
const { createRobotOSCommandService } = require("./robotics/robot_os_commands");
const { saveEnvelope } = require("./robotics/robot_os_envelopes");
const { packageHashOf } = require("./robotics/robot_package_install");

const { publicKey, privateKey } = crypto.generateKeyPairSync("ed25519");
const publicPem = publicKey.export({ type: "spki", format: "pem" });
const keyId = packages.keyIdOf(publicKey);
const files = { "driver/lidar.py": Buffer.from("class LidarAdapter: ...\n"), "README.md": Buffer.from("# Lidar driver\n") };
const manifest = (change = {}) => packages.signManifest({
  id: "com.acme.lidar-driver", name: "Acme lidar driver", author: "Acme Robotics", version: "1.2.0", kind: "sensor-adapter",
  supportedHardware: ["Acme L2 lidar"], operatingSystems: ["Ubuntu 24.04"], rosDistributions: ["jazzy"], dependencies: [],
  capabilities: ["read_sensor"], permissions: ["read-sensors"], safetyConstraints: ["Read only: publishes scans, commands nothing."], documentation: "README.md",
  tests: { level: "simulation", passed: 12, total: 12, evidence: "tests/ in the package" },
  files: Object.entries(files).map(([file, bytes]) => ({ path: file, sha256: packages.sha256(bytes), size: bytes.length })),
  ...change,
}, privateKey, keyId);
const encoded = Object.fromEntries(Object.entries(files).map(([file, bytes]) => [file, bytes.toString("base64")]));

const person = { via: "session", email: "asha@example.test" };
const agent = { via: "api-key" };
const secrets = { rb_asha: "asha-robot-secret", rb_asha2: "asha-robot2-secret", rb_bo: "bo-robot-secret" };
const robots = {
  u_asha: [{ id: "rb_asha", name: "Rover", status: "enrolled" }, { id: "rb_asha2", name: "Rover 2", status: "enrolled" }],
  u_bo: [{ id: "rb_bo", name: "Bo's rover", status: "enrolled" }],
};
const robotics = {
  listRobots: async (_db, userId) => robots[userId] || [],
  getRobot: async (_db, userId, id) => { const robot = (robots[userId] || []).find((item) => item.id === id); if (!robot) throw Object.assign(new Error("No such robot."), { status: 404, reason: "not-found" }); return robot; },
};
const owners = { rb_asha: "u_asha", rb_asha2: "u_asha", rb_bo: "u_bo" };
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "hannah-robot-packages-"));

let db;
let commands;
let ops;

/** The robot's next sync: run each pending command through the real dispatcher, and deliver its ack as the bridge does. */
async function robotSyncs(robotId) {
  const acks = [];
  for (const command of await commands.pending(db, robotId)) {
    const run = spawnSync("python3", [path.join(__dirname, "test-fixtures", "robot_os_dispatch.py"), path.join(tmp, robotId)], { input: JSON.stringify({ secret: secrets[robotId], robotId, command, trustedKeys: [{ owner: "Acme Robotics", publicKey: publicPem }], facts: {} }), encoding: "utf8" });
    assert.equal(run.status, 0, run.stderr);
    const payload = JSON.parse(run.stdout);
    await saveEnvelope(db, { envelope_id: `env_${crypto.randomBytes(6).toString("hex")}`, robot_id: robotId, ts_ms: Date.now(), kind: "command_ack", payload, signature: "x" }, { ownerMap: owners });
    await commands.ack(db, { robotId, commandId: payload.commandId, ok: payload.ok === true, reason: payload.reason });
    await ops.onCommandAck(db, { userId: owners[robotId], robotId, commandId: payload.commandId, ok: payload.ok === true, reason: payload.reason });
    acks.push({ capability: command.capability, ...payload });
  }
  return acks;
}

test.before(async () => {
  db = await testDatabase();
  commands = createRobotOSCommandService({ secrets });
  ops = createRobotOps({ robotics, robotOSCommands: commands });
  await ops.addKey(db, "u_asha", person, { owner: "Acme Robotics", publicKey: publicPem });
});
test.after(() => fs.rmSync(tmp, { recursive: true, force: true }));

test("the package hash is the same bytes the signature covers, and Python computes the same one", () => {
  const signed = manifest();
  const { signature: _signature, ...rest } = signed;
  assert.equal(packageHashOf(signed), packages.sha256(Buffer.from(packages.canonical(rest))));
  const script = "import json,sys; sys.path.insert(0, sys.argv[1]); from hannah_robot_os.updates.robot_package import package_hash; print(package_hash(json.loads(sys.stdin.read())))";
  const run = spawnSync("python3", ["-c", script, path.join(__dirname, "..", "robot-os", "src")], { input: JSON.stringify(signed), encoding: "utf8" });
  assert.equal(run.stdout.trim(), packageHashOf(signed), run.stderr);
});

test("a signed package goes to the robot as a signed command; the robot verifies it itself and installs it", async () => {
  const sent = await ops.robotPackages.install(db, "u_asha", person, { robotId: "rb_asha", manifest: manifest(), files: encoded });
  assert.equal(sent.install.status, "sent");
  const acks = await robotSyncs("rb_asha");
  assert.equal(acks.length, 1);
  assert.equal(acks[0].ok, true, acks[0].reason);
  assert.equal(acks[0].package.packageHash, packageHashOf(manifest()));
  assert.equal(fs.readFileSync(path.join(tmp, "rb_asha", "packages", "installed", "com.acme.lidar-driver", "1.2.0", "driver", "lidar.py"), "utf8"), files["driver/lidar.py"].toString());
  const [install] = await ops.robotPackages.listInstalls(db, "u_asha", { robotId: "rb_asha" });
  assert.equal(install.status, "installed");
});

test("the server refuses what it can check, and the robot refuses what was changed on the way", async () => {
  // Changed file: the server's own check refuses it before anything is queued.
  await assert.rejects(ops.robotPackages.install(db, "u_asha", person, { robotId: "rb_asha", manifest: manifest(), files: { ...encoded, "driver/lidar.py": Buffer.from("import os\n").toString("base64") } }), (error) => error.status === 422);
  // Only a signed-in person; only the account's own robots.
  await assert.rejects(ops.robotPackages.install(db, "u_asha", agent, { robotId: "rb_asha", manifest: manifest(), files: encoded }), (error) => error.status === 403);
  await assert.rejects(ops.robotPackages.install(db, "u_bo", person, { robotId: "rb_asha", manifest: manifest(), files: encoded }), (error) => error.status === 404);
  // Bo hasn't pinned Acme's key: his account refuses the same package.
  await assert.rejects(ops.robotPackages.install(db, "u_bo", person, { robotId: "rb_bo", manifest: manifest(), files: encoded }), (error) => error.status === 422 && /don't trust/.test(error.message));
  // A command altered after the server signed it (the manifest swapped in the queue) is refused by the robot.
  await ops.robotPackages.install(db, "u_asha", person, { robotId: "rb_asha2", manifest: manifest({ version: "1.2.1" }), files: encoded });
  const row = (await db.query("SELECT id, params FROM hannah_robot_os_commands WHERE robot_id = 'rb_asha2' AND status = 'pending'")).rows[0];
  const params = JSON.parse(row.params);
  params.manifest.permissions = ["read-sensors", "filesystem"];
  await db.query("UPDATE hannah_robot_os_commands SET params = $1 WHERE id = $2", [JSON.stringify(params), row.id]);
  const [ack] = await robotSyncs("rb_asha2");
  assert.equal(ack.ok, false);
  const [install] = await ops.robotPackages.listInstalls(db, "u_asha", { robotId: "rb_asha2" });
  assert.equal(install.status, "refused");
});

test("revoking a package: the server refuses it, every robot gets the list, and a robot reports it still has it", async () => {
  const hash = packageHashOf(manifest());
  await assert.rejects(ops.robotPackages.revoke(db, "u_asha", agent, { kind: "package", value: hash, reason: "bad build" }), (error) => error.status === 403);
  const revoked = await ops.robotPackages.revoke(db, "u_asha", person, { kind: "package", value: hash, reason: "bad build" });
  assert.equal(revoked.installsMarked, 1);
  assert.deepEqual(revoked.pushed.sentTo.map((item) => item.robotId).sort(), ["rb_asha", "rb_asha2"]);
  assert.deepEqual(revoked.list.packages, [hash]);
  assert.equal(revoked.list.version, 1);
  // Bo's robots get nothing from Asha's list, and his list is empty.
  assert.deepEqual(await commands.pending(db, "rb_bo"), []);
  assert.equal((await ops.robotPackages.revocationList(db, "u_bo")).version, 0);
  // The server won't send it again.
  await assert.rejects(ops.robotPackages.install(db, "u_asha", person, { robotId: "rb_asha2", manifest: manifest(), files: encoded }), (error) => error.status === 409 && error.reason === "revoked");
  // The robot that has it takes the list and reports it.
  const [ack] = await robotSyncs("rb_asha");
  assert.equal(ack.capability, "package.revocations");
  assert.equal(ack.ok, true, ack.reason);
  assert.deepEqual(ack.revokedInstalled.map((item) => item.packageHash), [hash]);
  const [install] = await ops.robotPackages.listInstalls(db, "u_asha", { robotId: "rb_asha" });
  assert.equal(install.status, "revoked-installed");
});

test("revoking the publisher key: the robot refuses a package from it at install even if the server's list was bypassed", async () => {
  await ops.revokeKey(db, "u_asha", person, keyId);
  const list = await ops.robotPackages.revocationList(db, "u_asha");
  assert.deepEqual(list.keys, [keyId]);
  assert.equal(list.version, 2);
  const acks = await robotSyncs("rb_asha2"); // the package list, then the key list
  assert.ok(acks.every((item) => item.ok));
  assert.equal(acks[acks.length - 1].revocationsVersion, 2);
  // A command for another package by the revoked key, queued directly (as if the server's own check were skipped): the robot refuses it.
  await commands.issue(db, { userId: "u_asha", robotId: "rb_asha2", capability: "package.install", params: { manifest: manifest({ version: "2.0.0" }), files: encoded, packageHash: packageHashOf(manifest({ version: "2.0.0" })) } });
  const [ack] = await robotSyncs("rb_asha2");
  assert.equal(ack.ok, false);
  assert.match(ack.reason, /publisher key .* is revoked/);
});
