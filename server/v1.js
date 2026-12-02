"use strict";

/**
 * Versioned, OpenAI-compatible developer API.
 *
 *   GET  /v1/models            models this credential can use, plus "hannah-auto"
 *   POST /v1/chat/completions  chat completions, with optional SSE streaming
 *   GET  /v1/usage             today's estimated spend and budget
 *
 * Model ids are "<provider>/<model>" (for example "groq/openai/gpt-oss-120b"),
 * a bare model id for the default provider, or "hannah-auto" to let HANNAH
 * route by request complexity. Tools follow OpenAI semantics: HANNAH returns
 * tool calls for the caller to run; it never executes them on this route.
 *
 * With "hannah-auto", an optional `hannah.routing` body field picks the mode
 * ({ mode: "quality" | "balanced" | "budget" | "fastest" | "local" |
 * "private" | "offline" | "custom", providers?, maxTier?, localOnly? }).
 * HANNAH then chooses across every provider the credential may use. Local
 * only and Offline stay on this machine; Private stays on hardware the owner
 * controls. None of them reaches a hosted provider, routed or pinned.
 *
 * Routed requests only go to a model with what the request needs
 * (response_format, streaming, context; see capabilities.js), or get a 409
 * capability_unavailable. A pinned model is kept and its gaps are listed in
 * hannah.limitations. response_format is requested in the prompt (the
 * adapters don't forward it natively yet) and hannah.structuredOutput says
 * whether the reply parsed.
 */

const express = require("express");
const { randomUUID } = require("node:crypto");
const { defaultModelFor, getProvider, listProviders } = require("./providers/catalog");
const { ensureServed, isChatModel } = require("./providers/runtime");
const { servedStatus } = require("./providers/served");
const { streamProvider } = require("./providers/runtime");
const gateway = require("./gateway");
const modelRouter = require("./router");
const { describeCandidate, normalizeResponseFormat, requirementsFor } = require("./capabilities");

const MAX_MESSAGES = 100;
const MAX_TOTAL_CHARS = 400_000;
const AUTO_MODELS = new Set(["hannah-auto", "auto"]);

function openAiError(res, status, message, code, type = "invalid_request_error") {
  return res.status(status).json({ error: { message, type, code } });
}

function textContent(content) {
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return null;
  const parts = [];
  for (const part of content) {
    if (part?.type === "text" && typeof part.text === "string") parts.push(part.text);
    else return null;
  }
  return parts.join("\n");
}

/** Validate and normalize OpenAI-style messages. Returns null when invalid. */
function normalizeMessages(messages) {
  if (!Array.isArray(messages) || !messages.length || messages.length > MAX_MESSAGES) return null;
  let total = 0;
  const result = [];
  for (const message of messages) {
    if (!message || !["system", "user", "assistant", "tool"].includes(message.role)) return null;
    const hasCalls = message.role === "assistant" && Array.isArray(message.tool_calls) && message.tool_calls.length > 0;
    const content = message.content === null && hasCalls ? "" : textContent(message.content);
    if (content === null) return { unsupported: "Only text content is supported on /v1/chat/completions; image and audio parts aren't yet." };
    total += content.length;
    if (message.role === "tool" && typeof message.tool_call_id !== "string") return null;
    const normalized = { role: message.role, content };
    if (message.role === "tool") normalized.tool_call_id = message.tool_call_id.slice(0, 200);
    if (hasCalls) {
      normalized.tool_calls = message.tool_calls.slice(0, 16).map((call) => ({
        id: String(call?.id || "").slice(0, 200),
        type: "function",
        function: { name: String(call?.function?.name || "").slice(0, 64), arguments: typeof call?.function?.arguments === "string" ? call.function.arguments : JSON.stringify(call?.function?.arguments || {}) },
      }));
    }
    result.push(normalized);
  }
  return total > MAX_TOTAL_CHARS ? null : result;
}

function normalizeTools(tools) {
  if (tools === undefined) return [];
  if (!Array.isArray(tools) || tools.length > 64) return null;
  const result = [];
  for (const tool of tools) {
    const fn = tool?.function;
    if (tool?.type !== "function" || !fn || typeof fn.name !== "string" || !/^[A-Za-z0-9_-]{1,64}$/.test(fn.name)) return null;
    const parameters = fn.parameters && typeof fn.parameters === "object" ? fn.parameters : { type: "object", properties: {} };
    if (JSON.stringify(parameters).length > 20_000) return null;
    result.push({ type: "function", function: { name: fn.name, description: typeof fn.description === "string" ? fn.description.slice(0, 2000) : "", parameters } });
  }
  return result;
}

/** "groq/openai/gpt-oss-120b" → provider groq + model openai/gpt-oss-120b. */
function parseModelRef(value, fallbackProviderId) {
  const raw = typeof value === "string" ? value.trim() : "";
  if (!raw || AUTO_MODELS.has(raw.toLowerCase())) return { auto: true, providerId: fallbackProviderId, model: "" };
  const known = new Set(listProviders().map((provider) => provider.id));
  const slash = raw.indexOf("/");
  if (slash > 0 && known.has(raw.slice(0, slash))) return { auto: false, providerId: raw.slice(0, slash), model: raw.slice(slash + 1), explicitProvider: true };
  return { auto: false, providerId: fallbackProviderId, model: raw };
}

/** The final stream chunk's hannah field, only when there's something to say. */
function streamHannah(routing, extras) {
  const hannah = { ...(routing ? { routing } : {}), ...extras };
  return Object.keys(hannah).length ? { hannah } : {};
}

function createV1Router({ getRequestProvider, allowedProviderIds = () => null, usableProviders = () => [], defaultProviderId, timeoutMs, chatLimiter }) {
  const router = express.Router();

  router.get("/models", async (req, res) => {
    const allowed = allowedProviderIds(req, res);
    const providers = listProviders().filter((provider) => (allowed ? allowed.has(provider.id) : provider.configured));
    // List what each provider serves today: no retired models, and no speech or classifier models.
    const resolved = new Map(providers.map((provider) => { try { return [provider.id, getRequestProvider(req, provider.id)]; } catch { return [provider.id, null]; } }));
    await ensureServed([...resolved.values()]);
    const data = [{ id: "hannah-auto", object: "model", created: 0, owned_by: "hannah", hannah: { description: "HANNAH picks a model by request complexity, within the routing mode and what the request needs.", modes: modelRouter.MODES } }];
    for (const provider of providers) {
      // Describe from the resolved provider when this caller can reach it, else from the catalog entry.
      const target = resolved.get(provider.id)?.provider || { ...getProvider(provider.id), baseUrl: provider.baseUrl };
      const health = modelRouter.providerHealth(provider.id);
      for (const model of provider.models) {
        if (!isChatModel(model.id) || servedStatus(provider.id, model.id) === false) continue;
        data.push({
          id: `${provider.id}/${model.id}`,
          object: "model",
          created: 0,
          owned_by: provider.label,
          // tools/vision/context kept for older callers; capabilities is the full descriptor (null = unknown).
          hannah: { tools: Boolean(model.tools), vision: Boolean(model.vision), context: model.context ?? null, capabilities: describeCandidate(target, model.id, health) },
        });
      }
    }
    res.json({ object: "list", data });
  });

  router.get("/usage", async (req, res) => {
    await gateway.hydrateSpend(res.locals.hannahApiTokenId);
    res.json({ object: "usage", day: new Date().toISOString().slice(0, 10), ...gateway.budgetStatus(res.locals.hannahApiTokenId, req.get("x-hannah-daily-budget")), note: "Estimated from list prices; free tiers and unpriced models count as $0." });
  });

  router.post("/chat/completions", chatLimiter, async (req, res) => {
    const body = req.body || {};
    const ref = parseModelRef(body.model, req.get("x-hannah-provider") || defaultProviderId(req, res));
    let policy;
    try {
      policy = modelRouter.normalizeRouting(body.hannah?.routing);
    } catch (error) {
      return openAiError(res, 400, error.message, error.code);
    }
    const messages = normalizeMessages(body.messages);
    if (messages?.unsupported) {
      // Image and audio parts need a model that takes them. Say so first when none
      // within the routing mode does; either way this route doesn't carry them yet.
      const rawNeeds = requirementsFor({ messages: body.messages });
      if (ref.auto && policy && (rawNeeds.vision || rawNeeds.audioIn)) {
        const usableNow = usableProviders(req, res).filter((item) => !modelRouter.privacyBlocks(policy, item.provider));
        try {
          modelRouter.route({ messages: [{ role: "user", content: "" }], policy, usableProviders: usableNow.map((item) => item.provider), needs: { vision: rawNeeds.vision, audioIn: rawNeeds.audioIn } });
        } catch (error) {
          if (error instanceof modelRouter.RoutingError) return openAiError(res, error.status, error.message, error.code);
          throw error;
        }
      }
      return openAiError(res, 400, `${messages.unsupported} To ask about an image, use POST /api/vision/describe.`, "unsupported_content");
    }
    if (!messages) return openAiError(res, 400, "messages must be 1–100 valid chat messages.", "invalid_messages");
    const tools = normalizeTools(body.tools);
    if (!tools) return openAiError(res, 400, "tools must be up to 64 OpenAI function tools.", "invalid_tools");
    let responseFormat;
    try {
      responseFormat = normalizeResponseFormat(body.response_format);
    } catch (error) {
      return openAiError(res, 400, error.message, "invalid_response_format");
    }
    const stream = body.stream === true;
    const maxTokens = Number.isInteger(body.max_tokens ?? body.max_completion_tokens) ? Math.min(8192, Math.max(1, body.max_tokens ?? body.max_completion_tokens)) : undefined;
    const temperature = Number.isFinite(body.temperature) ? Math.min(2, Math.max(0, body.temperature)) : undefined;

    let target;
    let decision = null;
    let usable = [];
    let limitations = [];
    if (ref.auto && policy) {
      // Providers outside the privacy boundary are never contacted, not even for their model list.
      usable = usableProviders(req, res).filter((item) => !modelRouter.privacyBlocks(policy, item.provider));
      await ensureServed(usable);
      try {
        decision = modelRouter.route({ messages, tools, policy, responseFormat, stream, usableProviders: usable.map((item) => item.provider), preferredProviderId: req.get("x-hannah-provider") || undefined });
      } catch (error) {
        if (error instanceof modelRouter.RoutingError) return openAiError(res, error.status, error.message, error.code);
        throw error;
      }
      target = usable.find((item) => item.provider.id === decision.providerId);
    } else {
      try {
        target = getRequestProvider(req, ref.providerId);
      } catch (error) {
        return openAiError(res, error.status || 400, error.message, error.reason || "provider_unavailable");
      }
      if (modelRouter.privacyBlocks(policy, target.provider)) {
        return openAiError(res, 403, modelRouter.privacyBlockedMessage(policy, target.provider), "privacy_blocked", "permission_error");
      }
    }
    const credentialId = res.locals.hannahApiTokenId;
    const callerBudget = req.get("x-hannah-daily-budget");
    let budget;
    await gateway.hydrateSpend(credentialId);
    try {
      budget = gateway.assertWithinBudget(credentialId, callerBudget);
    } catch (error) {
      return openAiError(res, 429, error.message, "budget_exceeded", "insufficient_quota");
    }

    if (ref.auto) await ensureServed(target);
    let model = ref.model || defaultModelFor(target.provider);
    let routing = null;
    if (decision) {
      model = decision.model;
      routing = decision;
    } else if (ref.auto) {
      const classification = gateway.classifyRequest(messages, tools);
      const pick = gateway.pickAutoModel(target.provider.id, classification, { needsTools: tools.length > 0, budgetTight: budget.tight });
      if (pick?.model) model = pick.model;
      routing = { ...classification, model, tier: pick?.tier, reason: pick?.reason };
    }
    // Not routed by capability: the chosen model is kept and its gaps are said.
    if (!decision) limitations = modelRouter.manualLimitations({ provider: target.provider, model, messages, tools, responseFormat, stream }).limitations;
    const id = `chatcmpl-${randomUUID().replace(/-/g, "")}`;
    const created = Math.floor(Date.now() / 1000);
    const publicModel = (providerId, name) => `${providerId}/${name}`;

    const hannahExtras = (structured) => ({
      ...(limitations.length ? { limitations } : {}),
      ...(structured ? { structuredOutput: structured } : {}),
    });

    if (stream) {
      res.setHeader("Content-Type", "text/event-stream");
      res.setHeader("Cache-Control", "no-cache, no-transform");
      res.setHeader("X-Accel-Buffering", "no");
      const send = (payload) => res.write(`data: ${JSON.stringify(payload)}\n\n`);
      const chunk = (delta, finish = null) => send({ id, object: "chat.completion.chunk", created, model: publicModel(target.provider.id, model), choices: [{ index: 0, delta, finish_reason: finish }] });
      const abort = new AbortController();
      res.on("close", () => abort.abort());
      chunk({ role: "assistant", content: "" });
      try {
        let result;
        if (tools.length && !gateway.modelSupportsTools(target.provider.id, model)) {
          const message = await gateway.complete({ provider: target.provider, apiKey: target.apiKey, model, messages, tools, timeoutMs, maxTokens, temperature, singleModel: Boolean(decision) || !ref.auto, responseFormat });
          if (message.content) chunk({ content: message.content });
          result = { content: message.content, tool_calls: message.tool_calls, usage: message.usage || {} };
        } else {
          result = await streamProvider({ provider: target.provider, apiKey: target.apiKey, model, messages, tools, systemPrompt: gateway.structuredOutputInstruction(responseFormat), timeoutMs, maxTokens, temperature, signal: abort.signal, onDelta: (delta) => chunk(delta) });
        }
        const calls = result.tool_calls || [];
        if (calls.length) chunk({ tool_calls: calls.map((call, index) => ({ index, ...call })) });
        chunk({}, calls.length ? "tool_calls" : "stop");
        gateway.recordSpend(credentialId, model, result.usage?.promptTokens, result.usage?.completionTokens);
        send({ id, object: "chat.completion.chunk", created, model: publicModel(target.provider.id, model), choices: [], usage: { prompt_tokens: result.usage?.promptTokens ?? null, completion_tokens: result.usage?.completionTokens ?? null, total_tokens: result.usage?.totalTokens ?? null }, ...streamHannah(routing, hannahExtras(calls.length ? null : gateway.checkStructuredReply(result.content, responseFormat))) });
      } catch (error) {
        if (!abort.signal.aborted) {
          const normalized = gateway.normalizeProviderError(error, target.provider.label);
          send({ error: { message: normalized.message, type: "api_error", code: normalized.code } });
        }
      }
      res.write("data: [DONE]\n\n");
      return res.end();
    }

    try {
      // Routed requests fall back to the router's alternatives, which already obey the policy.
      const alternatives = decision ? new Map(decision.alternatives.map((choice) => [choice.providerId, choice.model])) : null;
      const providers = decision
        ? [target.provider.id, ...alternatives.keys()].filter((id, index, all) => all.indexOf(id) === index).slice(0, 3)
        : ref.auto && !ref.explicitProvider ? gateway.providerFallbacks(target.provider.id, { byok: Boolean(res.locals.hannahByok), allowed: allowedProviderIds(req, res) }) : [target.provider.id];
      const message = await gateway.completeWithFallback({
        providers,
        resolve: (providerId) => {
          if (providerId === target.provider.id) return target;
          if (decision) {
            const next = usable.find((item) => item.provider.id === providerId);
            if (!next || modelRouter.privacyBlocks(policy, next.provider)) throw new Error("Fallback provider not allowed.");
            return { ...next, model: alternatives.get(providerId) };
          }
          return getRequestProvider(req, providerId);
        },
        model,
        messages,
        tools,
        timeoutMs,
        maxTokens,
        temperature,
        // A routed request uses only the models route() checked: the provider's own model chain
        // could fall back to one that lacks the vision, structured output or context it needs.
        singleModel: Boolean(decision) || !ref.auto,
        responseFormat,
      });
      const usedModel = message.model || model;
      gateway.recordSpend(credentialId, usedModel, message.usage?.promptTokens, message.usage?.completionTokens);
      res.locals.tokenUsage = { provider: message.providerId, model: usedModel, inputTokens: message.usage?.promptTokens, outputTokens: message.usage?.completionTokens };
      const calls = Array.isArray(message.tool_calls) ? message.tool_calls : [];
      return res.json({
        id,
        object: "chat.completion",
        created,
        model: publicModel(message.providerId, usedModel),
        choices: [{ index: 0, message: { role: "assistant", content: calls.length && !message.content ? null : message.content, ...(calls.length ? { tool_calls: calls } : {}) }, finish_reason: calls.length ? "tool_calls" : message.finishReason === "length" ? "length" : "stop" }],
        usage: { prompt_tokens: message.usage?.promptTokens ?? null, completion_tokens: message.usage?.completionTokens ?? null, total_tokens: message.usage?.totalTokens ?? null },
        hannah: { provider: message.providerLabel, toolMode: message.toolMode, ...(routing ? { routing } : {}), ...hannahExtras(message.structuredOutput || null), budget: gateway.budgetStatus(credentialId, callerBudget) },
      });
    } catch (error) {
      const normalized = gateway.normalizeProviderError(error, error.providerLabel || target.provider.label);
      if (normalized.status === 429 && error.retryAfter) res.setHeader("Retry-After", String(error.retryAfter));
      return openAiError(res, normalized.status, normalized.message, normalized.code, normalized.code === "auth" ? "authentication_error" : "api_error");
    }
  });

  return router;
}

module.exports = { createV1Router, normalizeMessages, normalizeTools, parseModelRef };
