"use strict";

/**
 * HANNAH model router: decides which provider and model answer a request.
 *
 * The gateway (gateway.js) moves bytes; this module makes the decision. It
 * classifies the request, collects every model the caller may use, filters by
 * the caller's routing policy, ranks what's left for the chosen mode, and
 * returns the choice with its reason, alternatives, limitations and a cost
 * estimate where a verified price exists.
 *
 * Modes:
 *   quality   the most capable model available
 *   balanced  fit the model to the request (the default)
 *   budget    the cheapest model that can still do the job
 *   fastest   lowest measured latency, then models profiled as fast
 *   local     only models on this machine: an endpoint on loopback or a unix
 *             socket. Nothing leaves the machine, not even to the LAN.
 *   private   only hardware the owner controls: this machine, a private
 *             network address, or a server declared in
 *             HANNAH_SELF_HOSTED_PROVIDERS (a VPS). Never a cloud AI provider.
 *   offline   only models on this machine, and nothing that needs the
 *             internet: hosted providers aren't even asked for their model
 *             lists. (The app's own browser/on-device modes are offline too.)
 *   custom    the caller's own provider list and tier ceiling
 *
 * Privacy is enforced here, in code, for every candidate and every fallback:
 * a request never crosses its mode's boundary, and a fallback never widens it.
 *
 * Capabilities are negotiated per request (capabilities.js): images need a
 * vision model, a response_format needs structured output, a long prompt
 * needs the context. A routed request goes only to a model that meets them
 * (409 capability_unavailable otherwise); a pinned model is kept and its
 * gaps are listed in the limitations.
 */

const profiles = require("../shared/model-profiles.json");
const { defaultModelFor } = require("./providers/catalog");
const { knownPriceFor, verifiedPriceFor } = require("./cost-tracking");
const { classifyRequest, modelSupportsTools } = require("./gateway");
const { servedStatus } = require("./providers/served");
const capabilities = require("./capabilities");

const { onThisDevice, selfHosted } = capabilities;
const MODES = ["quality", "balanced", "budget", "fastest", "local", "private", "offline", "custom"];
/** The privacy boundary each mode enforces: "this-device", "self-hosted" or none. */
const BOUNDARY = { local: "this-device", offline: "this-device", private: "self-hosted" };
const TIERS = ["small", "efficient", "strong", "frontier"];
const TIER_RANK = { small: 1, efficient: 2, strong: 3, frontier: 4, unrated: 2 };
const DESIRED = { simple: 1, standard: 2.5, complex: 4 };
/** Lowest tier that can reasonably handle each request level (budget and fastest modes). */
const NEEDED = { simple: 1, standard: 2, complex: 3 };
/** Reply length assumed for estimates, in tokens. Stated in every estimate. */
const ASSUMED_OUTPUT_TOKENS = 700;

class RoutingError extends Error {
  constructor(message, code, status = 400, details = undefined) {
    super(message);
    this.code = code;
    this.status = status;
    if (details) this.details = details;
  }
}

/** Validate a routing policy from a request. Unknown fields are ignored; bad values are rejected. */
function normalizeRouting(raw) {
  if (raw === undefined || raw === null) return null;
  if (typeof raw !== "object" || Array.isArray(raw)) throw new RoutingError("The routing settings are invalid.", "invalid_routing");
  const mode = raw.mode === undefined ? "balanced" : raw.mode;
  if (!MODES.includes(mode)) throw new RoutingError(`Routing mode must be one of: ${MODES.join(", ")}.`, "invalid_routing");
  let providers = null;
  if (raw.providers !== undefined) {
    if (!Array.isArray(raw.providers) || raw.providers.length > 25 || !raw.providers.every((id) => typeof id === "string" && /^[a-z0-9_-]{1,40}$/.test(id))) {
      throw new RoutingError("Custom routing providers must be a list of provider ids.", "invalid_routing");
    }
    providers = raw.providers.length ? [...new Set(raw.providers)] : null;
  }
  let maxTier = null;
  if (raw.maxTier !== undefined && raw.maxTier !== null) {
    if (!TIERS.includes(raw.maxTier)) throw new RoutingError(`maxTier must be one of: ${TIERS.join(", ")}.`, "invalid_routing");
    maxTier = raw.maxTier;
  }
  const boundary = BOUNDARY[mode] || (mode === "custom" && raw.localOnly === true ? "self-hosted" : null);
  return { mode, providers: mode === "custom" ? providers : null, maxTier: mode === "custom" ? maxTier : null, localOnly: boundary !== null, boundary };
}

/** The policy's privacy boundary (older policy objects carry only localOnly). */
function boundaryOf(policy) {
  if (!policy) return null;
  if (policy.boundary !== undefined) return policy.boundary;
  return BOUNDARY[policy.mode] || (policy.localOnly ? "self-hosted" : null);
}

/** Whether a policy forbids sending this provider the request. */
function privacyBlocks(policy, provider) {
  const boundary = boundaryOf(policy);
  if (boundary === "this-device") return !onThisDevice(provider);
  if (boundary === "self-hosted") return !selfHosted(provider);
  return false;
}

/** Why a pinned provider was refused, in the words of the mode. */
function privacyBlockedMessage(policy, provider) {
  const name = provider?.label || "that provider";
  if (policy?.mode === "local") return `Local only is on, so HANNAH won't send this to ${name}: it isn't running on this machine. Pick a model served on this machine (loopback) or change the routing mode.`;
  if (policy?.mode === "offline") return `Offline mode is on, so HANNAH won't send this to ${name}: only models on this machine, with nothing sent over the internet, are allowed. Pick a model served on this machine or change the routing mode.`;
  return `${policy?.mode === "private" ? "Private mode" : "Self-hosted-only routing"} is on, so HANNAH won't send this to ${name}, a hosted provider. Pick a self-hosted model or change the routing mode.`;
}

// ---------------------------------------------------------------------------
// Provider health and measured latency, per process. Real outcomes only.

const HEALTH_WINDOW_MS = 60_000;
const stats = new Map();

function recordOutcome(providerId, { ok, latencyMs, retryable = true, now = Date.now() } = {}) {
  if (!providerId) return;
  const entry = stats.get(providerId) || { latencyMs: null, samples: 0, failures: 0, lastFailureAt: 0 };
  if (ok) {
    entry.failures = 0;
    if (Number.isFinite(latencyMs) && latencyMs >= 0) {
      entry.latencyMs = entry.latencyMs === null ? latencyMs : entry.latencyMs * 0.7 + latencyMs * 0.3;
      entry.samples += 1;
    }
  } else if (retryable) {
    entry.failures += 1;
    entry.lastFailureAt = now;
  }
  stats.set(providerId, entry);
}

function providerHealth(providerId, now = Date.now()) {
  const entry = stats.get(providerId);
  // observed: whether this process has seen any real outcome for the provider.
  if (!entry) return { healthy: true, latencyMs: null, samples: 0, observed: false };
  const coolingDown = entry.failures >= 3 && now - entry.lastFailureAt < HEALTH_WINDOW_MS;
  return { healthy: !coolingDown, latencyMs: entry.samples >= 3 ? Math.round(entry.latencyMs) : null, samples: entry.samples, observed: true };
}

function resetStats() {
  stats.clear();
}

// ---------------------------------------------------------------------------
// Candidates and scoring

/** Every model the caller could use, from the providers they're allowed to reach. */
function collectCandidates(usableProviders, requirements) {
  const out = [];
  // Catalog models that document a capability the request needs join the
  // pool too (unrated unless profiled), so an image or a JSON-schema request
  // can reach the provider's model that does it.
  const special = Boolean(requirements && (requirements.vision || requirements.audioIn || requirements.structuredOutput));
  for (const provider of usableProviders) {
    const seen = new Set();
    const add = (model, tier, strengths, speed) => {
      if (!model || seen.has(model)) return;
      const preset = provider.models.find((item) => item.id === model);
      if (preset?.notes && /not chat/i.test(preset.notes)) return;
      // The provider's live list doesn't have it: it was retired.
      if (servedStatus(provider.id, model) === false) return;
      seen.add(model);
      const descriptor = capabilities.describeCandidate(provider, model, providerHealth(provider.id));
      out.push({ provider, model, tier, strengths, speed, context: descriptor.context, local: selfHosted(provider), descriptor });
    };
    for (const profile of profiles.hosted.filter((item) => item.provider === provider.id)) add(profile.model, profile.tier, profile.strengths, profile.speed);
    // Local and unprofiled providers: their configured default model, unrated.
    add(defaultModelFor(provider), "unrated", [], "standard");
    if (special) {
      for (const preset of provider.models) {
        if (!capabilities.unmet(capabilities.describeCandidate(provider, preset.id), { ...requirements, contextTokens: 0 }).missing.length) add(preset.id, "unrated", [], "standard");
      }
    }
  }
  return out;
}

function priceScore(candidate) {
  if (candidate.local) return 0;
  const price = knownPriceFor(candidate.model);
  if (price) return price.input * 0.3 + price.output;
  return candidate.provider.free ? 0.2 : 3; // Unknown paid price: assume it isn't cheap.
}

function scoreCandidate(candidate, classification, mode, { preferredProviderId, budgetTight }) {
  const rank = TIER_RANK[candidate.tier] || 2;
  const strength = candidate.strengths.includes(classification.task) ? 1 : 0;
  const health = providerHealth(candidate.provider.id);
  let score;
  if (mode === "quality") {
    score = rank * 2 + strength;
  } else if (mode === "budget") {
    score = (rank < NEEDED[classification.level] ? -6 : 0) - priceScore(candidate) * 2 - rank * 0.2 + strength * 0.3;
  } else if (mode === "fastest") {
    const latency = health.latencyMs;
    score = (rank < NEEDED[classification.level] - 1 ? -6 : 0)
      + (latency !== null ? 3 - latency / 1000 : candidate.speed === "fast" ? 2 : candidate.speed === "slow" ? 0 : 1)
      + strength * 0.3;
  } else {
    const desired = Math.min(DESIRED[classification.level], budgetTight ? 2 : 4);
    score = rank >= desired ? 3 - (rank - desired) * 0.7 : 3 - (desired - rank) * 1.3;
    score += strength;
    if (candidate.speed === "fast") score += 0.3;
    score -= priceScore(candidate) * (budgetTight ? 0.15 : 0.05);
  }
  if (candidate.tier === "unrated" && !candidate.local) score -= 0.5;
  if (candidate.provider.id === preferredProviderId) score += 0.4;
  if (!health.healthy) score -= 20;
  return score;
}

function estimateFor(candidate, inputTokens) {
  const base = { inputTokens, outputTokens: ASSUMED_OUTPUT_TOKENS, assumption: `about ${ASSUMED_OUTPUT_TOKENS} reply tokens` };
  if (candidate.local) return { ...base, usd: 0, basis: "local", note: "Runs on self-hosted hardware; no per-token charge from a provider." };
  const price = verifiedPriceFor(candidate.model);
  if (!price) {
    return { ...base, usd: null, basis: "unverified", note: candidate.provider.free ? "No verified price on file. This provider may offer a free tier; check its pricing page." : "No verified price on file, so HANNAH doesn't show an estimate." };
  }
  const usd = (inputTokens * price.input + ASSUMED_OUTPUT_TOKENS * price.output) / 1_000_000;
  return { ...base, usd: Number(usd.toFixed(6)), basis: "verified", verified: price.verified, source: price.source };
}

function textLength(content) {
  if (typeof content === "string") return content.length;
  if (!Array.isArray(content)) return 0;
  return content.reduce((sum, part) => sum + (part?.type === "text" && typeof part.text === "string" ? part.text.length : 0), 0);
}

function approximateTokens(messages, overheadChars = 0) {
  const chars = messages.reduce((sum, message) => sum + textLength(message.content), 0) + overheadChars;
  return Math.ceil(chars / 4) + messages.length * 4;
}

const MODE_LABELS = {
  quality: "Best quality", balanced: "Balanced", budget: "Budget", fastest: "Fastest", local: "Local only", private: "Private", offline: "Offline", custom: "Custom",
};

/** The error when the policy leaves no model, saying exactly what the mode permits. */
function noRouteError(effective) {
  if (effective.mode === "local") {
    return new RoutingError("Local only uses models running on this machine (a loopback address such as 127.0.0.1), and none is set up. Start Ollama, LM Studio, llama.cpp or vLLM on this machine with a model configured, or choose another mode.", "no_local_route", 409);
  }
  if (effective.mode === "offline") {
    return new RoutingError("Offline mode uses only models running on this machine and nothing that needs the internet, and none is set up. Start Ollama, LM Studio, llama.cpp or vLLM on this machine, use the app's browser or on-device mode, or choose another mode.", "no_offline_route", 409);
  }
  if (boundaryOf(effective) === "self-hosted") {
    return new RoutingError(
      "Private mode only uses models on hardware you control (this machine, your local network, or a server listed in HANNAH_SELF_HOSTED_PROVIDERS), and none is set up on this server. Connect Ollama, LM Studio, llama.cpp or vLLM (with a model configured), run a model on this device, or choose another mode.",
      "no_private_route",
      409,
    );
  }
  return new RoutingError(
    effective.mode === "custom" ? "No model you can use matches your custom routing rules. Widen the provider list or the tier limit." : "No model is available for this request. Add a provider key or connect a local model.",
    "no_route",
    409,
  );
}

/** Name what no allowed model can do, for a 409 capability_unavailable. */
function capabilityError(pool, requirements, effective) {
  const failing = pool.map((candidate) => capabilities.unmet(candidate.descriptor, requirements).missing);
  const everywhere = [...new Set(failing.flat())].filter((capability) => failing.every((list) => list.includes(capability)));
  const named = everywhere.length ? everywhere : [...new Set(failing.flat())];
  const labels = named.map((capability) => capabilities.CAPABILITY_LABELS[capability]);
  const boundary = boundaryOf(effective);
  const scope = boundary === "this-device" ? "on this machine" : boundary === "self-hosted" ? "on hardware you control" : effective.mode === "custom" ? "within your custom rules" : "that you can use";
  const what = everywhere.length ? labels.join(" and ") : `${labels.join(" and ")} together`;
  const context = named.includes("context") ? ` The conversation is about ${requirements.contextTokens.toLocaleString("en-US")} tokens.` : "";
  return new RoutingError(
    `No model ${scope} offers ${what}, so HANNAH won't send this request to one that can't do it.${context} Connect a model that does, pick one manually, or change the request.`,
    "capability_unavailable",
    409,
    { missing: named, requirements },
  );
}

/**
 * Choose a provider and model.
 *
 * @param {object} input
 * @param {Array} input.messages        conversation (role, content)
 * @param {Array} [input.tools]         tool schemas the request carries
 * @param {object|null} input.policy    from normalizeRouting()
 * @param {string} [input.routeHint]    "simple" | "standard" | "complex" from a specialist agent
 * @param {Array} input.usableProviders providers this caller may reach (already filtered by credentials)
 * @param {string} [input.preferredProviderId] the provider picked in the app, a tie-breaker
 * @param {boolean} [input.budgetTight] the daily cap is nearly used
 * @param {number} [input.overheadChars] system prompt and memory size, for the estimate
 * @param {object} [input.responseFormat] from capabilities.normalizeResponseFormat()
 * @param {boolean} [input.stream]      the caller wants a streamed reply
 * @param {object} [input.needs]        extra needs stated by a caller that can't send the payload
 *                                      itself (route preview): { vision, audioIn, structuredOutput, streaming }
 */
function route({ messages, tools = [], policy, routeHint, usableProviders, preferredProviderId, budgetTight = false, overheadChars = 0, responseFormat = null, stream = false, needs = null }) {
  const effective = policy || { mode: "balanced", providers: null, maxTier: null, localOnly: false, boundary: null };
  const classification = classifyRequest(messages, tools);
  if (["simple", "standard", "complex"].includes(routeHint)) {
    classification.level = routeHint;
    classification.reasons = [...classification.reasons, `${routeHint} requested by the specialist agent`];
  }

  const limitations = [];
  const inputTokens = approximateTokens(messages, overheadChars);
  const requirements = capabilities.mergeNeeds(capabilities.requirementsFor({ messages, tools, responseFormat, stream, contextTokens: inputTokens }), needs);
  // The privacy boundary comes first and is never relaxed, for any candidate or fallback.
  let pool = collectCandidates(usableProviders.filter((provider) => !privacyBlocks(effective, provider)), requirements);
  if (effective.providers) pool = pool.filter((candidate) => effective.providers.includes(candidate.provider.id));
  if (effective.maxTier) pool = pool.filter((candidate) => (TIER_RANK[candidate.tier] || 2) <= TIER_RANK[effective.maxTier]);

  if (!pool.length) throw noRouteError(effective);
  const capable = pool.filter((candidate) => !capabilities.unmet(candidate.descriptor, requirements).missing.length);
  if (!capable.length) throw capabilityError(pool, requirements, effective);
  pool = capable;

  const ranked = pool
    .map((candidate) => ({ candidate, score: scoreCandidate(candidate, classification, effective.mode, { preferredProviderId, budgetTight }) }))
    .sort((a, b) => b.score - a.score);
  const [best, ...rest] = ranked.map((item) => item.candidate);

  const health = providerHealth(best.provider.id);
  if (!health.healthy) limitations.push(`${best.provider.label} failed several times in the last minute; it's the only option left.`);
  if (tools.length && !modelSupportsTools(best.provider.id, best.model)) limitations.push("This model has no native tool calling, so tools are described in the prompt instead.");
  // What isn't documented either way is said, not assumed (tools are covered just above).
  const { unknown } = capabilities.unmet(best.descriptor, requirements);
  limitations.push(...capabilities.describeGaps({ missing: [], unknown: unknown.filter((capability) => capability !== "tools") }, requirements, best.descriptor));
  if (budgetTight) limitations.push("Today's budget is nearly used, so HANNAH is favouring cheaper models.");
  if (best.tier === "unrated") limitations.push("HANNAH has no quality profile for this model.");

  const modeReason = {
    quality: "the most capable model you can use",
    balanced: `a ${best.tier === "unrated" ? "suitable" : best.tier} model for a ${classification.level} ${classification.task} request`,
    budget: "the lowest-cost model that can handle this request",
    fastest: health.latencyMs !== null ? `the fastest measured model (about ${health.latencyMs} ms)` : "a model profiled as fast",
    local: "a model running on this machine; nothing leaves it",
    private: "a model on hardware you control; nothing goes to a cloud AI provider",
    offline: "a model running on this machine, with nothing sent over the internet",
    custom: "the best match within your custom rules",
  }[effective.mode];

  const describe = (candidate) => ({
    providerId: candidate.provider.id,
    providerLabel: candidate.provider.label,
    model: candidate.model,
    tier: candidate.tier,
    local: candidate.local,
    privacyClass: candidate.descriptor.privacy,
    estimate: estimateFor(candidate, inputTokens),
  });

  // Alternatives: the next distinct choices, preferring other providers so a fallback can survive an outage.
  const alternatives = [];
  const seen = new Set([`${best.provider.id}/${best.model}`]);
  for (const candidate of [...rest.filter((item) => item.provider.id !== best.provider.id), ...rest]) {
    const key = `${candidate.provider.id}/${candidate.model}`;
    if (seen.has(key)) continue;
    seen.add(key);
    alternatives.push(describe(candidate));
    if (alternatives.length === 3) break;
  }

  return {
    mode: effective.mode,
    modeLabel: MODE_LABELS[effective.mode],
    level: classification.level,
    task: classification.task,
    reasons: classification.reasons,
    ...describe(best),
    reason: `${MODE_LABELS[effective.mode]}: ${modeReason} (${classification.reasons.join(", ")}).`,
    alternatives,
    limitations,
    privacy: boundaryOf(effective) ? "local-only" : "any",
    boundary: boundaryOf(effective) || "any",
    requirements,
    capabilities: best.descriptor,
  };
}

/**
 * Capability gaps for a pinned (manual) choice: the user's model is kept,
 * and what it lacks for this request is said, never silently ignored.
 */
function manualLimitations({ provider, model, messages, tools = [], responseFormat = null, stream = false, overheadChars = 0 }) {
  const descriptor = capabilities.describeCandidate(provider, model, providerHealth(provider.id));
  const requirements = capabilities.requirementsFor({ messages, tools, responseFormat, stream, contextTokens: approximateTokens(messages, overheadChars) });
  const gaps = capabilities.unmet(descriptor, requirements);
  return { descriptor, requirements, missing: gaps.missing, limitations: capabilities.describeGaps(gaps, requirements, descriptor) };
}

/** The capability matrix for the providers a caller may use. Makes no network calls. */
function capabilityMatrix(providers) {
  return providers.map((provider) => {
    const health = providerHealth(provider.id);
    const models = provider.models
      .filter((preset) => !(preset.notes && /not chat/i.test(preset.notes)) && servedStatus(provider.id, preset.id) !== false)
      .map((preset) => preset.id);
    const configured = defaultModelFor(provider);
    if (configured && !models.includes(configured)) models.unshift(configured);
    return {
      providerId: provider.id,
      providerLabel: provider.label,
      privacy: capabilities.privacyClass(provider),
      healthy: health.observed ? health.healthy : null,
      latencyMs: health.latencyMs,
      samples: health.samples,
      models: models.map((model) => capabilities.describeCandidate(provider, model, health)),
    };
  });
}

module.exports = {
  ASSUMED_OUTPUT_TOKENS,
  MODES,
  MODE_LABELS,
  RoutingError,
  approximateTokens,
  boundaryOf,
  capabilityMatrix,
  manualLimitations,
  normalizeRouting,
  onThisDevice,
  privacyBlocks,
  privacyBlockedMessage,
  providerHealth,
  recordOutcome,
  resetStats,
  route,
  selfHosted,
};
