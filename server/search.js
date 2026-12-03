"use strict";

/**
 * Universal search over the signed-in account's own records.
 *
 *   GET /search?q=<text>&kinds=project,task,…&limit=<n>&perKind=<n>
 *
 * Every query is scoped to the authenticated account's user_id and uses
 * parameterized SQL; the search text is matched with LIKE, with %, _ and \
 * escaped so they match themselves. Only the columns a result needs are read:
 * vault secrets, device keys and ciphertext are never selected. Workforce
 * memory marked sensitive (or expired) is left out. Titles and snippets have
 * anything that looks like a key or password masked, and a row whose only
 * match was inside such a secret is dropped, so a secret can't be found by
 * guessing its prefix.
 *
 * Team-shared rows owned by another member are not included: search returns
 * what this account owns, nothing more.
 *
 * Results are typed: { kind, id, title, snippet, target: { screen, id } }.
 * `screen` names the app screen that opens the record (client/src/routes.ts).
 *
 * Not mounted here: the server's router list adds createSearchRouter().
 */

const express = require("express");
const { clean, fail, parse, withAccount } = require("./workforce/common");
const { looksSecret } = require("./workforce/memory");
const { redactSecrets } = require("./shares");

const KINDS = ["project", "task", "skill", "bot", "device", "memory", "routine", "artifact"];
const KIND_SET = new Set(KINDS);
const MAX_QUERY = 100;
const DEFAULT_PER_KIND = 8;
const MAX_PER_KIND = 25;
const DEFAULT_LIMIT = 40;
const MAX_LIMIT = 100;
const SNIPPET = 140;

/** LIKE pattern for a substring match: %, _ and the escape character itself match literally. */
function likePattern(text) {
  return `%${String(text).toLowerCase().replace(/[\\%_]/g, (char) => `\\${char}`)}%`;
}

/** The kinds asked for: all of them when none is given; unknown ones are refused. */
function parseKinds(value) {
  const raw = Array.isArray(value) ? value.join(",") : String(value ?? "");
  const asked = raw.split(",").map((item) => item.trim().toLowerCase()).filter(Boolean);
  if (!asked.length) return [...KINDS];
  const unknown = asked.filter((kind) => !KIND_SET.has(kind));
  if (unknown.length) throw fail(400, `Unknown kind: ${unknown.slice(0, 3).join(", ")}. Use ${KINDS.join(", ")}.`, "invalid");
  return KINDS.filter((kind) => asked.includes(kind));
}

function boundedInt(value, fallback, max) {
  if (value === undefined || value === null || value === "") return fallback;
  const number = Number(value);
  if (!Number.isFinite(number)) return fallback;
  return Math.max(1, Math.min(max, Math.trunc(number)));
}

const masked = (text) => redactSecrets(String(text ?? "").replace(/\s+/g, " ").trim());
const snippetOf = (...parts) => {
  const text = masked(parts.filter((part) => part !== null && part !== undefined && String(part).trim()).join(" · "));
  return text.length > SNIPPET ? `${text.slice(0, SNIPPET - 1)}…` : text;
};

/** 0 exact title, 1 title starts with, 2 a word in the title starts with, 3 title contains, 4 matched elsewhere. */
function matchRank(title, needle) {
  const lower = String(title).toLowerCase();
  if (lower === needle) return 0;
  if (lower.startsWith(needle)) return 1;
  if (lower.split(/[^a-z0-9]+/i).some((word) => word && word.startsWith(needle))) return 2;
  if (lower.includes(needle)) return 3;
  return 4;
}

/**
 * Each kind: the table's own columns to match on and how to turn a row into a
 * result. `match` lists searchable columns; `select` the ones read back.
 */
const SOURCES = {
  task: {
    sql: "SELECT id, title, objective, status, updated_at FROM hannah_workforce_tasks WHERE user_id = $1 AND (LOWER(title) LIKE $2 ESCAPE '\\' OR LOWER(objective) LIKE $2 ESCAPE '\\') ORDER BY updated_at DESC, id LIMIT $3",
    fields: (row) => [row.title, row.objective],
    result: (row) => ({ title: row.title, snippet: snippetOf(row.status, row.objective), target: { screen: "workforce", id: row.id } }),
  },
  skill: {
    sql: "SELECT id, name, description, status, updated_at FROM hannah_workforce_skills WHERE user_id = $1 AND archived_at IS NULL AND (LOWER(name) LIKE $2 ESCAPE '\\' OR LOWER(COALESCE(description, '')) LIKE $2 ESCAPE '\\') ORDER BY updated_at DESC, id LIMIT $3",
    fields: (row) => [row.name, row.description],
    result: (row) => ({ title: row.name, snippet: snippetOf(row.status, row.description), target: { screen: "skills", id: row.id } }),
  },
  bot: {
    sql: "SELECT id, name, description, role, status, updated_at FROM hannah_bots WHERE user_id = $1 AND archived_at IS NULL AND (LOWER(name) LIKE $2 ESCAPE '\\' OR LOWER(COALESCE(description, '')) LIKE $2 ESCAPE '\\' OR LOWER(COALESCE(role, '')) LIKE $2 ESCAPE '\\') ORDER BY updated_at DESC, id LIMIT $3",
    fields: (row) => [row.name, row.description, row.role],
    result: (row) => ({ title: row.name, snippet: snippetOf(row.role, row.description), target: { screen: "workforce", id: row.id } }),
  },
  device: {
    // Never profile, settings, keys or ciphertext: only what the device list shows.
    sql: "SELECT id, name, location, status, updated_at FROM hannah_devices WHERE user_id = $1 AND (LOWER(name) LIKE $2 ESCAPE '\\' OR LOWER(COALESCE(location, '')) LIKE $2 ESCAPE '\\') ORDER BY updated_at DESC, id LIMIT $3",
    fields: (row) => [row.name, row.location],
    result: (row) => ({ title: row.name, snippet: snippetOf(row.location, row.status), target: { screen: "devices", id: row.id } }),
  },
  memory: {
    sql: "SELECT id, scope, kind, content, updated_at FROM hannah_workforce_memory WHERE user_id = $1 AND sensitive = 0 AND (expires_at IS NULL OR expires_at > $4) AND LOWER(content) LIKE $2 ESCAPE '\\' ORDER BY updated_at DESC, id LIMIT $3",
    withNow: true,
    // Memory that looks like a credential is never shown, even masked.
    skip: (row) => looksSecret(String(row.content || "")),
    fields: (row) => [row.content],
    result: (row) => {
      const text = masked(row.content);
      return { title: text.length > 80 ? `${text.slice(0, 79)}…` : text, snippet: `${row.scope} ${row.kind}`, target: { screen: "workforce", id: row.id } };
    },
  },
  routine: {
    sql: "SELECT id, name, description, status, updated_at FROM hannah_routines WHERE user_id = $1 AND (LOWER(name) LIKE $2 ESCAPE '\\' OR LOWER(COALESCE(description, '')) LIKE $2 ESCAPE '\\') ORDER BY updated_at DESC, id LIMIT $3",
    fields: (row) => [row.name, row.description],
    result: (row) => ({ title: row.name, snippet: snippetOf(row.status, row.description), target: { screen: "routines", id: row.id } }),
  },
  artifact: {
    // Name and type only: the stored content and its storage key stay on the artifact screen.
    sql: "SELECT id, name, type, updated_at FROM hannah_artifacts WHERE user_id = $1 AND (LOWER(name) LIKE $2 ESCAPE '\\' OR LOWER(COALESCE(type, '')) LIKE $2 ESCAPE '\\') ORDER BY updated_at DESC, id LIMIT $3",
    fields: (row) => [row.name, row.type],
    result: (row) => ({ title: row.name, snippet: snippetOf(row.type), target: { screen: "artifacts", id: row.id } }),
  },
};

/** Projects live in the account's synced "projects" list (client/src/services/Projects.ts), not a table of their own. */
async function projectRows(db, userId, needle, fetchLimit) {
  const { rows } = await db.query("SELECT value, updated_at FROM hannah_user_data WHERE user_id = $1 AND namespace = 'projects'", [userId]);
  const list = parse(rows[0]?.value, []);
  if (!Array.isArray(list)) return [];
  return list
    .filter((item) => item && typeof item === "object" && typeof item.id === "string" && typeof item.name === "string")
    .map((item) => ({ id: clean(item.id, 80), name: clean(item.name, 120), instructions: typeof item.instructions === "string" ? item.instructions : "", updated_at: Number(item.updatedAt) || 0 }))
    .filter((item) => item.id && (item.name.toLowerCase().includes(needle) || item.instructions.toLowerCase().includes(needle)))
    .sort((a, b) => b.updated_at - a.updated_at || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0))
    .slice(0, fetchLimit);
}

SOURCES.project = {
  load: projectRows,
  fields: (row) => [row.name, row.instructions],
  result: (row) => ({ title: row.name, snippet: snippetOf(row.instructions), target: { screen: "conversation", id: row.id } }),
};

/**
 * Search one account. Returns { query, results, groups } where groups counts
 * results per kind and says which kinds failed (a failing kind never fails
 * the others).
 */
async function searchAccount(db, userId, { q, kinds = KINDS, perKind = DEFAULT_PER_KIND, limit = DEFAULT_LIMIT, now = Date.now() } = {}) {
  if (!userId) throw fail(401, "Sign in to search your account.", "sign-in");
  const query = clean(q, MAX_QUERY);
  const needle = query.toLowerCase();
  if (!needle) return { query, results: [], groups: {} };
  const pattern = likePattern(needle);
  // Read a few extra rows so dropping masked-only matches still fills the group.
  const fetchLimit = Math.min(perKind * 3, MAX_PER_KIND * 3);
  const groups = {};
  const collected = [];
  await Promise.all(kinds.map(async (kind) => {
    const source = SOURCES[kind];
    try {
      const rows = source.load
        ? await source.load(db, userId, needle, fetchLimit)
        : (await db.query(source.sql, source.withNow ? [userId, pattern, fetchLimit, now] : [userId, pattern, fetchLimit])).rows;
      const kept = [];
      for (const row of rows) {
        if (source.skip?.(row)) continue;
        // The match must survive masking: a hit only inside a secret doesn't count.
        if (!source.fields(row).some((field) => masked(field).toLowerCase().includes(needle))) continue;
        const shaped = source.result(row);
        const title = masked(shaped.title) || "Untitled";
        kept.push({ kind, id: String(row.id), title, snippet: shaped.snippet, target: shaped.target, rank: matchRank(title, needle), updatedAt: Number(row.updated_at) || 0 });
      }
      kept.sort(compare);
      const picked = kept.slice(0, perKind);
      groups[kind] = { count: picked.length, status: "ok" };
      collected.push(...picked);
    } catch (error) {
      console.error(`Search of ${kind} failed (${error?.code || error?.name || "error"}).`);
      groups[kind] = { count: 0, status: "unavailable" };
    }
  }));
  collected.sort(compare);
  const results = collected.slice(0, limit).map(({ rank: _rank, updatedAt: _updatedAt, ...result }) => result);
  return { query, results, groups };
}

/** Best title match first, then the kind order, then newest, then id: the same input always gives the same order. */
function compare(a, b) {
  return a.rank - b.rank
    || KINDS.indexOf(a.kind) - KINDS.indexOf(b.kind)
    || b.updatedAt - a.updatedAt
    || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0);
}

function createSearchRouter() {
  const router = express.Router();
  router.get("/search", withAccount(async (req, res, db, account) => {
    const kinds = parseKinds(req.query.kinds);
    const perKind = boundedInt(req.query.perKind, DEFAULT_PER_KIND, MAX_PER_KIND);
    const limit = boundedInt(req.query.limit, DEFAULT_LIMIT, MAX_LIMIT);
    const result = await searchAccount(db, account.id, { q: req.query.q, kinds, perKind, limit });
    res.set("Cache-Control", "no-store");
    res.json({ ...result, kinds });
  }));
  return router;
}

module.exports = { DEFAULT_LIMIT, DEFAULT_PER_KIND, KINDS, MAX_LIMIT, MAX_PER_KIND, createSearchRouter, likePattern, matchRank, parseKinds, searchAccount };
