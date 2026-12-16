"use strict";

/**
 * POST /api/pilot/doctor — the server half of HANNAH Pilot's doctor
 * (client/src/services/pilot/doctor.ts): which AI providers this caller can
 * use (names and whether they have a model that sees images; never keys), and
 * whether the planner model answers one tiny call. Same credentials and
 * provider rules as chat (getRequestProvider in index.js); rate limited per
 * credential because each check is a real model call.
 */
const express = require("express");
const { createRateLimiter } = require("./api-security");
const { defaultModelFor, getProvider } = require("./providers/catalog");
const { callProviderMeasured } = require("./providers/runtime");

const PROBE_TIMEOUT_MS = 15_000;
const ID_PATTERN = /^[a-z0-9-]{1,40}$/;
const MODEL_PATTERN = /^[A-Za-z0-9._:/@+-]{1,160}$/;

/** true / false where the catalog says, null where it doesn't. */
function modelVision(provider, model) {
  const preset = (getProvider(provider?.id)?.models || provider?.models || []).find((item) => item.id === model);
  return typeof preset?.vision === "boolean" ? preset.vision : null;
}

function providerSeesImages(provider) {
  return (getProvider(provider?.id)?.models || provider?.models || []).some((item) => item.vision === true);
}

/** A provider error in plain words, without echoing anything that could hold a key. */
function probeError(error) {
  if (error?.name === "TimeoutError" || error?.name === "AbortError") return `No answer within ${PROBE_TIMEOUT_MS / 1000} seconds.`;
  const status = Number(error?.status || error?.statusCode);
  if (status === 401 || status === 403) return "The provider refused the key.";
  if (status === 404) return "The provider doesn't know this model.";
  if (status === 429) return "The provider is rate limiting this key right now.";
  if (Number.isFinite(status) && status >= 500) return `The provider had an error (HTTP ${status}).`;
  if (error instanceof TypeError || ["ECONNREFUSED", "ENOTFOUND", "EAI_AGAIN", "ECONNRESET"].includes(error?.code)) return "The provider couldn't be reached.";
  return "The provider returned an error.";
}

function createPilotDoctorRouter({ getRequestProvider, preferredProviderId, usableProviders, timeoutMs = PROBE_TIMEOUT_MS, call = callProviderMeasured, limit = 6, windowMs = 60_000 }) {
  const router = express.Router();
  const limiter = createRateLimiter({ limit, windowMs });

  router.post("/pilot/doctor", limiter, express.json({ limit: "4kb" }), async (req, res) => {
    const body = req.body && typeof req.body === "object" ? req.body : {};
    const wantedProvider = typeof body.provider === "string" && ID_PATTERN.test(body.provider.trim().toLowerCase()) ? body.provider.trim().toLowerCase() : "";
    const wantedModel = typeof body.model === "string" && MODEL_PATTERN.test(body.model.trim()) ? body.model.trim() : "";

    let usable = [];
    try {
      usable = usableProviders(req, res);
    } catch {
      usable = [];
    }
    const providers = usable.map(({ provider }) => ({ id: provider.id, label: provider.label, vision: providerSeesImages(provider) }));

    // The planner: the provider the person picked when they can use it, else their default.
    let target = null;
    const ids = new Set(usable.map(({ provider }) => provider.id));
    const choice = wantedProvider && ids.has(wantedProvider) ? wantedProvider : preferredProviderId(req, res);
    try {
      target = getRequestProvider(req, choice);
    } catch {
      target = usable[0] || null;
    }
    if (!target) return res.json({ providers, planner: null });

    const { provider, apiKey } = target;
    const model = (wantedProvider === provider.id && wantedModel) || defaultModelFor(provider);
    const planner = { provider: { id: provider.id, label: provider.label }, model, vision: modelVision(provider, model), answered: false, latencyMs: null, error: null };
    const started = Date.now();
    try {
      const result = await call({
        provider,
        apiKey,
        model,
        messages: [{ role: "user", content: "Reply with the single word OK." }],
        systemPrompt: "",
        timeoutMs: Math.min(timeoutMs, PROBE_TIMEOUT_MS),
        maxTokens: 8,
        temperature: 0,
      });
      planner.answered = typeof result?.message?.content === "string";
      planner.latencyMs = Date.now() - started;
      if (!planner.answered) planner.error = "The model answered without text.";
    } catch (error) {
      planner.latencyMs = Date.now() - started;
      planner.error = probeError(error);
    }
    res.set("Cache-Control", "no-store");
    return res.json({ providers, planner });
  });

  return router;
}

module.exports = { createPilotDoctorRouter, modelVision, probeError };
