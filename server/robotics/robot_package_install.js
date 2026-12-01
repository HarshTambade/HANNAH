"use strict";

/**
 * Installing a robot package (packages.js, `hannah-robot-package.json`) on one
 * of the owner's robots, and the account's revocation list.
 *
 * Install: the server checks the package the same way it checks one for
 * review (verifyPackage: complete manifest, Ed25519 signature by a publisher
 * key pinned to the account and not revoked, every file exactly as listed),
 * then checks the revocation list, then queues a Robot OS signed command,
 * `package.install`, carrying the manifest, the files and the current
 * revocation list. Nothing is pushed: the robot collects the command on its
 * next sync, verifies the command's signature (its own key), verifies the
 * package again itself with the publisher keys pinned on the robot (not the
 * server's word), refuses it when the key or the package hash is on the list,
 * and answers with an ack. The server records what the robot answered.
 *
 * Revocation list: entries are a publisher key (its key id) or one package
 * (the SHA-256 of its canonical manifest without the signature, the same
 * bytes the signature covers). Publisher keys revoked under Robot
 * operations → keys are on it too. The list only grows; its version is the
 * number of entries, so a robot can refuse an older list than the one it
 * has. It is served to each robot as a Robot OS signed command,
 * `package.revocations` (HMAC with that robot's own key, like every command),
 * whenever it changes, and inside every install command. A robot answers
 * with the installed packages that the list now revokes; those are recorded.
 *
 * What this is not: a sandbox. The robot stores the verified files; it does
 * not run them. Running installed code on a robot needs isolation that isn't
 * built and can't be tested without a robot.
 */
const crypto = require("node:crypto");
const packages = require("./packages");

const SCHEMA = "hannah-revocations/1";
const MAX_FILES_BYTES = 256 * 1024;
const KEY_ID = /^[0-9a-f]{16}$/;
const HASH = /^[0-9a-f]{64}$/;

const fail = (status, message, reason, extra = {}) => Object.assign(new Error(message), { status, reason, ...extra });
const clean = (value, max) => String(value ?? "").replace(/[\u0000-\u001f\u007f]/g, " ").trim().slice(0, max);
const parse = (text, fallback = null) => { try { return text ? JSON.parse(text) ?? fallback : fallback; } catch { return fallback; } };
const newId = (prefix) => `${prefix}_${crypto.randomBytes(9).toString("hex")}`;

/** The package's identity on the revocation list: SHA-256 of what its signature covers. */
function packageHashOf(manifest) {
  const { signature: _signature, ...rest } = manifest || {};
  return packages.sha256(Buffer.from(packages.canonical(rest), "utf8"));
}

/** Is this package revoked by the list? The reason, or null. */
function revokedBy(list, { keyId, packageHash }) {
  const entry = (list?.entries || []).find((item) => (item.kind === "key" && item.value === keyId) || (item.kind === "package" && item.value === packageHash));
  if (!entry) return null;
  return entry.kind === "key" ? `its publisher key ${keyId} was revoked: ${entry.reason}` : `this package was revoked: ${entry.reason}`;
}

function createRobotPackageInstaller({ robotics, robotOSCommands = null, listKeys, audit = async () => {}, now = () => Date.now() } = {}) {
  const requirePerson = (actor, what) => { if (actor?.via !== "session") throw fail(403, `Only a signed-in person, in the app, can ${what}. A developer key or an agent can't.`, "session-required"); };

  /** The account's list, in a fixed order, so the same list is always the same bytes. */
  async function revocationList(db, userId) {
    const own = (await db.query("SELECT kind, value, reason, revoked_at FROM hannah_robot_package_revocations WHERE user_id = $1", [userId])).rows
      .map((row) => ({ kind: row.kind, value: row.value, reason: row.reason, revokedAt: Number(row.revoked_at) }));
    const keys = (await listKeys(db, userId)).filter((key) => key.revokedAt && !own.some((item) => item.kind === "key" && item.value === key.keyId))
      .map((key) => ({ kind: "key", value: key.keyId, reason: `publisher key of ${key.owner} revoked`, revokedAt: key.revokedAt }));
    const entries = [...own, ...keys].sort((a, b) => (a.revokedAt - b.revokedAt) || a.kind.localeCompare(b.kind) || a.value.localeCompare(b.value));
    return {
      schema: SCHEMA, version: entries.length, issuedAt: entries.length ? entries[entries.length - 1].revokedAt : 0,
      keys: entries.filter((item) => item.kind === "key").map((item) => item.value), packages: entries.filter((item) => item.kind === "package").map((item) => item.value), entries,
    };
  }

  const installView = (row) => ({ id: row.id, robotId: row.robot_id, packageId: row.package_id, version: row.version, packageHash: row.package_hash, keyId: row.key_id, status: row.status, commandId: row.command_id || null, reason: row.reason || "", createdAt: Number(row.created_at), updatedAt: Number(row.updated_at) });
  async function listInstalls(db, userId, { robotId = null } = {}) {
    const rows = robotId
      ? (await db.query("SELECT * FROM hannah_robot_package_installs WHERE user_id = $1 AND robot_id = $2 ORDER BY created_at DESC", [userId, String(robotId)])).rows
      : (await db.query("SELECT * FROM hannah_robot_package_installs WHERE user_id = $1 ORDER BY created_at DESC LIMIT 500", [userId])).rows;
    return rows.map(installView);
  }

  function decodeFiles(input) {
    if (!input || typeof input !== "object" || Array.isArray(input)) throw fail(400, "Send the package's files as { \"relative/path\": base64 }.", "bad-request");
    const files = {};
    let total = 0;
    for (const [path, value] of Object.entries(input).slice(0, 200)) {
      if (typeof value !== "string") throw fail(400, `${clean(path, 80)} isn't base64 text.`, "bad-request");
      files[path] = Buffer.from(value, "base64");
      total += files[path].length;
    }
    if (total > MAX_FILES_BYTES) throw fail(413, `A package sent to a robot is at most ${MAX_FILES_BYTES / 1024} KB of files.`, "too-large");
    return files;
  }

  /** Check a package for this robot and queue the signed install command. */
  async function install(db, userId, actor, { robotId, manifest, files } = {}) {
    requirePerson(actor, "install a package on a robot");
    if (!robotOSCommands) throw fail(503, "Robot OS commands aren't available on this server.", "not-configured");
    const robot = await robotics.getRobot(db, userId, String(robotId || "")); // 404 for a robot in another account
    if (robot.status !== "enrolled") throw fail(409, `${robot.name} isn't enrolled.`, "not-enrolled");
    const decoded = decodeFiles(files);
    const report = packages.verifyPackage({ manifest, files: decoded, trustedKeys: await listKeys(db, userId) });
    if (!report.ok) throw fail(422, `Not sent. ${report.problems.slice(0, 4).join(" ")}`, "package-refused", { problems: report.problems });
    const packageHash = packageHashOf(manifest);
    const list = await revocationList(db, userId);
    const revoked = revokedBy(list, { keyId: manifest.signature.keyId, packageHash });
    if (revoked) throw fail(409, `Not sent: ${revoked}.`, "revoked");
    const command = await robotOSCommands.issue(db, {
      userId, robotId: robot.id, capability: "package.install",
      params: { packageId: manifest.id, version: manifest.version, packageHash, manifest, files: Object.fromEntries(Object.entries(decoded).map(([path, bytes]) => [path, bytes.toString("base64")])), revocations: list },
    });
    const at = now();
    const id = newId("rpi");
    await db.query("INSERT INTO hannah_robot_package_installs (user_id, id, robot_id, package_id, version, package_hash, key_id, status, command_id, reason, created_at, updated_at) VALUES ($1, $2, $3, $4, $5, $6, $7, 'sent', $8, '', $9, $9)",
      [userId, id, robot.id, manifest.id, manifest.version, packageHash, manifest.signature.keyId, command.id, at]);
    await audit(db, userId, "robot-package", id, "package-install-sent", actor, { robotId: robot.id, packageId: manifest.id, version: manifest.version, packageHash, commandId: command.id });
    return { install: installView((await db.query("SELECT * FROM hannah_robot_package_installs WHERE user_id = $1 AND id = $2", [userId, id])).rows[0]), review: report.review };
  }

  /** Send the current list to every enrolled robot in the account. A robot without a key is skipped and named. */
  async function pushRevocations(db, userId) {
    if (!robotOSCommands) return { sentTo: [], skipped: [] };
    const list = await revocationList(db, userId);
    const sentTo = [];
    const skipped = [];
    for (const robot of await robotics.listRobots(db, userId)) {
      if (robot.status !== "enrolled") continue;
      try {
        const command = await robotOSCommands.issue(db, { userId, robotId: robot.id, capability: "package.revocations", params: { revocations: list } });
        sentTo.push({ robotId: robot.id, commandId: command.id });
      } catch (error) {
        skipped.push({ robotId: robot.id, reason: error.reason || "not-sent" });
      }
    }
    return { sentTo, skipped, version: list.version };
  }

  /** Revoke a publisher key or one package. Installs of it are marked revoked at once, and every robot is sent the new list. */
  async function revoke(db, userId, actor, { kind, value, reason } = {}) {
    requirePerson(actor, "revoke a package or publisher key");
    const why = clean(reason, 300);
    if (!why) throw fail(400, "Say why it is revoked.", "bad-request");
    const text = String(value || "").trim().toLowerCase();
    if (kind === "key" ? !KEY_ID.test(text) : kind === "package" ? !HASH.test(text) : true) throw fail(400, "Revoke { kind: \"key\", value: <16-hex key id> } or { kind: \"package\", value: <64-hex package hash> }.", "bad-request");
    const existing = (await db.query("SELECT 1 FROM hannah_robot_package_revocations WHERE user_id = $1 AND kind = $2 AND value = $3", [userId, kind, text])).rows[0];
    if (existing) throw fail(409, "That is already revoked.", "duplicate");
    const at = now();
    await db.query("INSERT INTO hannah_robot_package_revocations (user_id, kind, value, reason, revoked_at) VALUES ($1, $2, $3, $4, $5)", [userId, kind, text, why, at]);
    const hit = await db.query(`UPDATE hannah_robot_package_installs SET status = 'revoked', reason = $1, updated_at = $2 WHERE user_id = $3 AND ${kind === "key" ? "key_id" : "package_hash"} = $4 AND status IN ('sent', 'installed')`, [`Revoked: ${why}`, at, userId, text]);
    await audit(db, userId, "robot-package", text, "package-revoked", actor, { kind, reason: why, installs: Number(hit.rowCount) || 0 });
    const pushed = await pushRevocations(db, userId);
    return { revoked: { kind, value: text, reason: why, revokedAt: at }, installsMarked: Number(hit.rowCount) || 0, list: await revocationList(db, userId), pushed };
  }

  /** The robot's ack, with what it carried beyond ok/reason: the stored envelope is read for that. */
  async function ackPayload(db, userId, robotId, commandId) {
    const rows = (await db.query("SELECT payload FROM hannah_robot_os_envelopes WHERE user_id = $1 AND robot_id = $2 AND kind = 'command_ack' ORDER BY received_at DESC LIMIT 50", [userId, robotId]).catch(() => ({ rows: [] }))).rows;
    for (const row of rows) { const payload = parse(row.payload, {}); if (payload.commandId === commandId) return payload; }
    return {};
  }

  /** Called for every Robot OS ack: settles an install, and records what a robot reports as installed and revoked. */
  async function onCommandAck(db, { userId, robotId, commandId, ok, reason = "" }) {
    if (!userId || !commandId) return null;
    const at = now();
    const row = (await db.query("SELECT * FROM hannah_robot_package_installs WHERE user_id = $1 AND robot_id = $2 AND command_id = $3", [userId, String(robotId), String(commandId)])).rows[0];
    if (row && row.status === "sent") {
      await db.query("UPDATE hannah_robot_package_installs SET status = $1, reason = $2, updated_at = $3 WHERE user_id = $4 AND id = $5", [ok ? "installed" : "refused", clean(reason, 500), at, userId, row.id]);
      await audit(db, userId, "robot-package", row.id, ok ? "package-installed" : "package-refused-by-robot", "robot", { robotId, reason: clean(reason, 200) });
    }
    const payload = await ackPayload(db, userId, String(robotId), String(commandId));
    const reported = Array.isArray(payload.revokedInstalled) ? payload.revokedInstalled.slice(0, 200) : [];
    for (const item of reported) {
      const hash = String(item?.packageHash || "").toLowerCase();
      if (!HASH.test(hash)) continue;
      const why = `The robot reports it still has this package and it is revoked${item.reason ? ` (${clean(item.reason, 200)})` : ""}.`;
      const known = await db.query("UPDATE hannah_robot_package_installs SET status = 'revoked-installed', reason = $1, updated_at = $2 WHERE user_id = $3 AND robot_id = $4 AND package_hash = $5", [why, at, userId, String(robotId), hash]);
      if (!Number(known.rowCount)) {
        await db.query("INSERT INTO hannah_robot_package_installs (user_id, id, robot_id, package_id, version, package_hash, key_id, status, command_id, reason, created_at, updated_at) VALUES ($1, $2, $3, $4, $5, $6, $7, 'revoked-installed', NULL, $8, $9, $9)",
          [userId, newId("rpi"), String(robotId), clean(item.packageId, 120) || "unknown", clean(item.version, 40) || "unknown", hash, clean(item.keyId, 16) || "unknown", why, at]);
      }
    }
    return { install: row ? row.id : null, reportedRevoked: reported.length };
  }

  return { install, listInstalls, onCommandAck, pushRevocations, revocationList, revoke };
}

module.exports = { SCHEMA, createRobotPackageInstaller, packageHashOf, revokedBy };
