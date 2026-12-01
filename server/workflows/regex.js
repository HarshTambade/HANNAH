"use strict";

/**
 * Regular expressions a person wrote into a workflow, run with a time limit.
 *
 * A pattern like (a+)+$ against a long line backtracks for minutes, and
 * workflows run on the server's own thread, so one such step would stall every
 * other request. Each match runs in a separate V8 context whose run is
 * interrupted after the limit; only strings go in and only JSON comes out.
 */
const vm = require("node:vm");

const TIME_LIMIT_MS = 1000;
const context = vm.createContext(Object.create(null));
const script = new vm.Script(`(() => {
  const { pattern, flags, text, mode, limit } = input;
  const regex = new RegExp(pattern, flags);
  if (mode === "test") return regex.test(text);
  const pick = (match) => ({ match: match[0], groups: match.slice(1), named: match.groups ? { ...match.groups } : null });
  if (mode === "all") {
    const found = [];
    for (const match of text.matchAll(regex)) { found.push(pick(match)); if (found.length >= limit) break; }
    return JSON.stringify(found);
  }
  const match = regex.exec(text);
  return JSON.stringify(match ? pick(match) : null);
})()`);

function run(input, { timeoutMs = TIME_LIMIT_MS, fail = (message) => new Error(message) } = {}) {
  context.input = { pattern: String(input.pattern), flags: String(input.flags || ""), text: String(input.text), mode: input.mode, limit: Number(input.limit) || 500 };
  try {
    return script.runInContext(context, { timeout: timeoutMs });
  } catch (error) {
    if (error?.code === "ERR_SCRIPT_EXECUTION_TIMEOUT") throw fail(`The pattern took longer than ${timeoutMs / 1000} second${timeoutMs === 1000 ? "" : "s"} on this text and was stopped. Simplify it (avoid nested repeats like (a+)+).`);
    throw fail(`That pattern isn't a valid regular expression: ${String(error?.message || error).slice(0, 200)}`);
  } finally {
    context.input = undefined;
  }
}

/** Whether `text` matches. */
const regexTest = (pattern, flags, text, options) => run({ pattern, flags, text, mode: "test" }, options) === true;

/** The first match, or every match (up to `limit`) when the flags include "g": { match, groups, named }. */
function regexMatch(pattern, flags, text, { limit = 500, ...options } = {}) {
  return JSON.parse(run({ pattern, flags, text, mode: String(flags).includes("g") ? "all" : "one", limit }, options));
}

module.exports = { TIME_LIMIT_MS, regexMatch, regexTest };
