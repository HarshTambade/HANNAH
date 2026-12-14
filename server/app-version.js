"use strict";

/**
 * The oldest HANNAH version that may still run (the forced-update floor).
 *
 * The apps compare their own version with { version, minVersion }: older than
 * minVersion shows a blocking "Update HANNAH" screen, older than version only
 * the dismissible notices. By default minVersion is the newest release, so
 * every release is required. HANNAH_MIN_APP_VERSION (for example 1.8.0) lowers
 * the floor so older versions only get the optional notice. The floor is never
 * above the newest version, so nobody is asked for an update that doesn't exist.
 */

const VERSION_PATTERN = /^v?\d+(\.\d+){0,3}(-[0-9A-Za-z.-]+)?$/;

function isVersion(value) {
  return typeof value === "string" && VERSION_PATTERN.test(value.trim());
}

/** Compare dotted versions numerically (1.10.0 > 1.9.3); a pre-release suffix sorts before its release. Same rules as the client's. */
function compareVersions(a, b) {
  const parse = (value) => {
    const [core, pre = ""] = String(value).trim().replace(/^v/i, "").split("-", 2);
    return { parts: core.split(".").map((part) => Number.parseInt(part, 10) || 0), pre };
  };
  const left = parse(a);
  const right = parse(b);
  for (let index = 0; index < Math.max(left.parts.length, right.parts.length); index += 1) {
    const diff = (left.parts[index] ?? 0) - (right.parts[index] ?? 0);
    if (diff) return diff > 0 ? 1 : -1;
  }
  if (left.pre === right.pre) return 0;
  if (!left.pre) return 1;
  if (!right.pre) return -1;
  return left.pre > right.pre ? 1 : -1;
}

/**
 * minVersion for a latest version: HANNAH_MIN_APP_VERSION when it's a valid
 * version below latest, otherwise latest itself.
 */
function minimumVersion(latest, configured = process.env.HANNAH_MIN_APP_VERSION) {
  const floor = typeof configured === "string" ? configured.trim().replace(/^v/i, "") : "";
  if (!isVersion(floor) || !isVersion(latest)) return latest;
  return compareVersions(floor, latest) < 0 ? floor : latest;
}

/** GET /api/version: the version of this deploy, for the website (which deploys with it). */
function versionHandler(serverVersion, { configured } = {}) {
  return (_req, res) => {
    res.setHeader("Cache-Control", "no-store");
    res.json({ version: serverVersion, minVersion: minimumVersion(serverVersion, configured ?? process.env.HANNAH_MIN_APP_VERSION) });
  };
}

module.exports = { compareVersions, isVersion, minimumVersion, versionHandler };
