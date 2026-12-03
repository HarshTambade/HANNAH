"use strict";

/**
 * Capability negotiation for the Model Gateway.
 *
 * Every candidate (provider + model) gets a descriptor of what it can do, and
 * every request gets a list of what it needs. The router (router.js) keeps
 * only candidates that meet the request; a pinned (manual) choice keeps the
 * user's model and reports the gaps instead.
 *
 * Descriptor fields are facts from the catalog (providers/catalog.js), from
 * HANNAH's curated profiles (shared/model-profiles.json) or measured in this
 * process (router.providerHealth). Anything nobody documented stays null and
 * is shown as unknown; nothing is guessed.
 *
 * Privacy classes:
 *   this-device   the endpoint is loopback (127.0.0.0/8, ::1, localhost) or a
 *                 unix socket on this machine
 *   self-hosted   hardware the owner controls: this machine, a private
 *                 network address, *.local, or a provider the operator lists
 *                 in HANNAH_SELF_HOSTED_PROVIDERS (for example a VPS)
 *   cloud         anything else
 */

const profiles = require("../shared/model-profiles.json");
const { isLocalHostname } = require("./providers/catalog");
const { verifiedPriceFor } = require("./cost-tracking");

const PRIVATE_IPV4 = /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|127\.)/;
const LOOPBACK_IPV4 = /^127\.\d{1,3}\.\d{1,3}\.\d{1,3}$/;

function parsedEndpoint(provider) {
  try {
    return new URL(provider.baseUrl);
  } catch {
    return null;
  }
}

/** Whether the provider's endpoint is on this machine: loopback or a unix socket. */
function onThisDevice(provider) {
  if (!provider) return false;
  const url = parsedEndpoint(provider);
  if (!url) return false;
  if (url.protocol === "unix:") return true;
  const host = url.hostname.toLowerCase();
  return isLocalHostname(host) || LOOPBACK_IPV4.test(host);
}

/**
 * Whether a provider runs on hardware the operator controls: the local
 * runtimes (Ollama, LM Studio, llama.cpp, vLLM), any provider whose endpoint
 * is loopback or a private network address, or one the operator lists in
 * HANNAH_SELF_HOSTED_PROVIDERS (for example a vLLM box on their own VPS).
 */
function selfHosted(provider) {
  if (!provider) return false;
  if (provider.local) return true;
  const declared = String(process.env.HANNAH_SELF_HOSTED_PROVIDERS || "").split(",").map((id) => id.trim().toLowerCase()).filter(Boolean);
  if (declared.includes(provider.id)) return true;
  if (onThisDevice(provider)) return true;
  const url = parsedEndpoint(provider);
  if (!url) return false;
  return PRIVATE_IPV4.test(url.hostname) || url.hostname.endsWith(".local");
}

/** "this-device" | "self-hosted" | "cloud" */
function privacyClass(provider) {
  if (onThisDevice(provider)) return "this-device";
  if (selfHosted(provider)) return "self-hosted";
  return "cloud";
}

// ---------------------------------------------------------------------------
// Requirements

const STRUCTURED_RANK = { json_object: 1, json_schema: 2 };

/**
 * Validate an OpenAI-style response_format. Returns null for plain text,
 * { type: "json_object" } or { type: "json_schema", name, schema }, and
 * throws for anything malformed.
 */
function normalizeResponseFormat(raw) {
  if (raw === undefined || raw === null) return null;
  if (typeof raw !== "object" || Array.isArray(raw)) throw new TypeError("response_format must be an object.");
  if (raw.type === "text") return null;
  if (raw.type === "json_object") return { type: "json_object" };
  if (raw.type === "json_schema") {
    const spec = raw.json_schema;
    if (!spec || typeof spec !== "object" || !spec.schema || typeof spec.schema !== "object") throw new TypeError("response_format.json_schema needs a schema object.");
    if (JSON.stringify(spec.schema).length > 20_000) throw new TypeError("response_format.json_schema.schema is too large.");
    const name = typeof spec.name === "string" && /^[A-Za-z0-9_-]{1,64}$/.test(spec.name) ? spec.name : "response";
    return { type: "json_schema", name, schema: spec.schema };
  }
  throw new TypeError("response_format.type must be text, json_object or json_schema.");
}

function hasPart(messages, types) {
  return messages.some((message) => Array.isArray(message?.content) && message.content.some((part) => types.includes(part?.type)));
}

/**
 * What a request needs from a model.
 *
 * @param {object} input
 * @param {Array} input.messages               may carry OpenAI content parts
 * @param {Array} [input.tools]
 * @param {object|null} [input.responseFormat] from normalizeResponseFormat()
 * @param {boolean} [input.stream]
 * @param {number} [input.contextTokens]       approximate prompt size
 */
function requirementsFor({ messages = [], tools = [], responseFormat = null, stream = false, contextTokens = 0 } = {}) {
  return {
    vision: hasPart(messages, ["image_url", "image"]),
    audioIn: hasPart(messages, ["input_audio", "audio"]),
    tools: tools.length > 0,
    structuredOutput: responseFormat ? responseFormat.type : null,
    streaming: stream === true,
    contextTokens: Number.isFinite(contextTokens) && contextTokens > 0 ? Math.ceil(contextTokens) : 0,
  };
}

/**
 * Add needs a caller states without sending the payload (a route preview
 * before an image is attached). Unknown or malformed fields are ignored;
 * needs only ever add requirements, never remove one.
 */
function mergeNeeds(requirements, needs) {
  if (!needs || typeof needs !== "object" || Array.isArray(needs)) return requirements;
  const merged = { ...requirements };
  if (needs.vision === true) merged.vision = true;
  if (needs.audioIn === true) merged.audioIn = true;
  if (needs.streaming === true) merged.streaming = true;
  if (needs.structuredOutput === "json_schema" || (needs.structuredOutput === "json_object" && merged.structuredOutput !== "json_schema")) merged.structuredOutput = needs.structuredOutput;
  return merged;
}

const CAPABILITY_LABELS = {
  vision: "image input (vision)",
  audioIn: "audio input",
  tools: "tool calling",
  structuredOutput: "structured output",
  streaming: "streaming",
  context: "a large enough context window",
};

/**
 * Which requirements a descriptor fails.
 *
 * Returns { missing: [capability], unknown: [capability] }. Missing means the
 * descriptor says it can't (or, for images, audio and structured output, that
 * nobody documented that it can: such a request can't be sent on a guess).
 * Unknown means it isn't documented either way and HANNAH proceeds, saying so.
 */
function unmet(descriptor, requirements) {
  const missing = [];
  const unknown = [];
  if (!requirements) return { missing, unknown };
  if (requirements.vision && descriptor.vision !== true) missing.push("vision");
  if (requirements.audioIn && descriptor.audioIn !== true) missing.push("audioIn");
  if (requirements.structuredOutput) {
    const has = STRUCTURED_RANK[descriptor.structuredOutput] || 0;
    if (has < STRUCTURED_RANK[requirements.structuredOutput]) missing.push("structuredOutput");
  }
  // Tools: a model without native tool calling gets them described in the
  // prompt (gateway.complete), so only an explicit "no" removes a model.
  if (requirements.tools) {
    if (descriptor.tools === false) missing.push("tools");
    else if (descriptor.tools === null) unknown.push("tools");
  }
  if (requirements.streaming) {
    if (descriptor.streaming === false) missing.push("streaming");
    else if (descriptor.streaming === null) unknown.push("streaming");
  }
  if (requirements.contextTokens) {
    if (descriptor.context === null) unknown.push("context");
    else if (requirements.contextTokens > descriptor.context) missing.push("context");
  }
  return { missing, unknown };
}

/** A sentence per gap, for a route's limitations. */
function describeGaps({ missing, unknown }, requirements, descriptor) {
  const lines = [];
  for (const capability of missing) {
    if (capability === "context") lines.push(`The conversation (about ${requirements.contextTokens.toLocaleString("en-US")} tokens) is larger than this model's ${descriptor.context.toLocaleString("en-US")}-token context.`);
    else if (capability === "structuredOutput") lines.push(`This model has no documented ${requirements.structuredOutput === "json_schema" ? "JSON-schema" : "JSON"} output, so the reply may not match the requested format.`);
    else lines.push(`This model has no documented ${CAPABILITY_LABELS[capability]}.`);
  }
  for (const capability of unknown) {
    if (capability === "context") lines.push("This model's context size isn't documented, so a long conversation may not fit.");
    else if (capability === "tools") lines.push("Native tool calling isn't documented for this model; if it refuses, tools are described in the prompt instead.");
    else lines.push(`${CAPABILITY_LABELS[capability][0].toUpperCase()}${CAPABILITY_LABELS[capability].slice(1)} isn't documented for this model.`);
  }
  return lines;
}

// ---------------------------------------------------------------------------
// Descriptors

function pick(...entries) {
  for (const [value, source] of entries) if (value !== undefined && value !== null) return [value, source];
  return [null, "unknown"];
}

/**
 * The capability descriptor for one provider + model.
 *
 * @param {object} provider  a catalog provider (resolved: baseUrl set)
 * @param {string} model
 * @param {object} [health]  router.providerHealth(provider.id)
 */
function describeCandidate(provider, model, health = null) {
  const preset = (provider?.models || []).find((item) => item.id === model) || null;
  const hosted = profiles.hosted.find((item) => item.provider === provider?.id && item.model === model) || null;
  const open = provider?.local ? profiles.open.find((item) => item.ollama === model || item.id === model) || null : null;
  const profile = hosted || open;
  const fieldSources = {};
  const field = (name, ...entries) => {
    const [value, source] = pick(...entries);
    fieldSources[name] = source;
    return value;
  };
  const privacy = privacyClass(provider);
  const context = field("context", [preset?.context, "catalog"], [open?.maxContext, "profile"]);
  const tools = field("tools", [preset?.tools, "catalog"], [open?.tools, "profile"]);
  const vision = field("vision", [preset?.vision, "catalog"], [hosted?.vision, "profile"], [open?.vision, "profile"]);
  const audioIn = field("audioIn", [preset?.audioIn, "catalog"]);
  const structuredOutput = field("structuredOutput", [preset?.structuredOutput, "catalog"], [provider?.structuredOutput, "catalog"]);
  const streaming = field("streaming", [preset?.streaming, "catalog"], [provider?.streaming, "catalog"]);
  const measured = Boolean(health?.observed);
  const latencyMs = Number.isFinite(health?.latencyMs) ? health.latencyMs : null;
  fieldSources.latencyMs = latencyMs === null ? "unknown" : "measured";
  const healthy = measured ? Boolean(health.healthy) : null;
  fieldSources.healthy = measured ? "measured" : "unknown";
  let costEstimate = null;
  if (privacy !== "cloud") {
    costEstimate = { inputPerMTok: 0, outputPerMTok: 0, basis: "self-hosted" };
    fieldSources.costEstimate = "catalog";
  } else {
    const price = verifiedPriceFor(model);
    if (price) costEstimate = { inputPerMTok: price.input, outputPerMTok: price.output, basis: "verified", verified: price.verified, source: price.source ?? null };
    fieldSources.costEstimate = price ? "catalog" : "unknown";
  }
  const source = preset ? "catalog" : profile ? "profile" : measured ? "measured" : "unknown";
  return {
    providerId: provider?.id ?? null,
    model,
    context,
    tools,
    structuredOutput,
    streaming,
    vision,
    audioIn,
    latencyMs,
    costEstimate,
    local: privacy === "this-device",
    healthy,
    privacy,
    tier: hosted?.tier || open?.tier || "unrated",
    source,
    fieldSources,
  };
}

module.exports = {
  CAPABILITY_LABELS,
  describeCandidate,
  describeGaps,
  mergeNeeds,
  normalizeResponseFormat,
  onThisDevice,
  privacyClass,
  requirementsFor,
  selfHosted,
  unmet,
};
