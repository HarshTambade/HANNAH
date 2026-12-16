/**
 * The decision lane's offline side: answer each bounded question without a
 * model when the server or provider is unavailable, and check a model's
 * answers before they're trusted. Heuristic answers carry low confidence, so
 * callers treat them as hints.
 */
import { gateCommand } from "./gate";
import { parseLine } from "./parser";
import type { PilotPlatform } from "./platform";
import type { DecisionAnswer, DecisionQuestion } from "./protocol";

export const MAX_QUESTIONS = 8;

const ADDRESSED = /^(hey |ok |okay )?hannah\b/i;
const IMPERATIVE = /^(please |can you |could you )?(open|close|click|press|type|scroll|go|show|find|search|switch|send|write|reply|play|pause|stop|start|turn|zoom|select|copy|paste|save|move|drag|point|how do i|where is|what's on)\b/i;

/** One heuristic answer. */
export function heuristicAnswer(question: DecisionQuestion, platform: PilotPlatform = "linux"): DecisionAnswer {
  switch (question.kind) {
    case "for-me": {
      const text = String(question.transcript || "").trim();
      if (ADDRESSED.test(text)) return { kind: "for-me", answer: true, confidence: 0.8, via: "heuristic" };
      if (IMPERATIVE.test(text) && text.split(/\s+/).length <= 20) return { kind: "for-me", answer: true, confidence: 0.6, via: "heuristic" };
      return { kind: "for-me", answer: false, confidence: 0.5, via: "heuristic" };
    }
    case "done":
      // Can't tell without looking: say "not done" with no confidence, so the planner keeps going.
      return { kind: "done", answer: false, confidence: 0, via: "heuristic" };
    case "risky": {
      const parsed = parseLine(question.command);
      if (!parsed.ok) return { kind: "risky", answer: true, confidence: 0.5, via: "heuristic" };
      const { decision } = gateCommand(parsed.command, { mode: "background", platform });
      return { kind: "risky", answer: decision.verdict !== "run", confidence: decision.verdict === "run" ? 0.4 : 0.7, via: "heuristic" };
    }
    case "stale":
      return { kind: "stale", answer: !question.plan.length, confidence: question.plan.length ? 0.2 : 0.7, via: "heuristic" };
    case "pick":
      return { kind: "pick", answer: question.options[0] ?? "", confidence: 0.1, via: "heuristic" };
  }
}

/** Whether a question is well formed (what the server would accept). */
export function validQuestion(question: unknown): question is DecisionQuestion {
  const q = question as DecisionQuestion;
  if (!q || typeof q !== "object") return false;
  const str = (value: unknown, max: number) => typeof value === "string" && value.length <= max;
  switch (q.kind) {
    case "for-me": return str(q.transcript, 2_000);
    case "done": return str(q.goal, 2_000);
    case "risky": return str(q.command, 2_000);
    case "stale": return Array.isArray(q.plan) && q.plan.length <= 40 && q.plan.every((step) => str(step, 600));
    case "pick": return str(q.question, 1_000) && Array.isArray(q.options) && q.options.length >= 1 && q.options.length <= 10 && q.options.every((option) => str(option, 200));
    default: return false;
  }
}

/** The model's answers if they fit the questions exactly, else null. */
export function checkAnswers(questions: DecisionQuestion[], answers: unknown): DecisionAnswer[] | null {
  if (!Array.isArray(answers) || answers.length !== questions.length) return null;
  const out: DecisionAnswer[] = [];
  for (let i = 0; i < questions.length; i += 1) {
    const q = questions[i];
    const a = answers[i] as { kind?: unknown; answer?: unknown; confidence?: unknown };
    if (!a || a.kind !== q.kind || typeof a.confidence !== "number" || !Number.isFinite(a.confidence) || a.confidence < 0 || a.confidence > 1) return null;
    if (q.kind === "pick") {
      if (typeof a.answer !== "string" || !q.options.includes(a.answer)) return null;
    } else if (typeof a.answer !== "boolean") return null;
    out.push({ kind: q.kind, answer: a.answer as boolean | string, confidence: a.confidence, via: "model" });
  }
  return out;
}
