import { describe, expect, it } from "vitest";
import type { ControlElement } from "../services/DesktopFiles";
import { gateCommand, riskyKeys, type GateContext } from "../services/pilot/gate";
import { parseLine } from "../services/pilot/parser";
import type { PilotCommand, PilotObservation } from "../services/pilot/protocol";

const cmd = (line: string): PilotCommand => {
  const parsed = parseLine(line);
  if (!parsed.ok) throw new Error(parsed.error);
  return parsed.command;
};
const observation = (over: Partial<PilotObservation> = {}): PilotObservation => ({
  observationId: "o1", observedAt: 1, app: { name: "TextEdit", bundleId: "com.apple.TextEdit" }, window: { title: "Untitled", index: 0 }, windows: [],
  focused: { role: "AXTextArea", label: "Body" }, dialogs: [], errors: [], text: "", elements: [], truncated: false, ...over,
});
const button = (label: string): ControlElement => ({ path: `p/${label}`, role: "AXButton", label });
const gate = (line: string, ctx: Partial<GateContext> = {}) => gateCommand(cmd(line), { mode: "background", platform: "macos", observation: observation(), ...ctx });
const verdict = (line: string, ctx: Partial<GateContext> = {}) => {
  const { decision } = gate(line, ctx);
  return decision.verdict === "confirm" ? `confirm:${decision.risk}` : decision.verdict;
};

describe("Pilot safety gate", () => {
  it("runs ordinary commands, ink and speech", () => {
    for (const line of ["click 10 10", "scroll 1 1 0 120", 'type "hello"', "press cmd+t", 'open "Notes"', "wait 10", 'say "hi"', "circle 1 2 3", "clear", 'done "ok"']) {
      expect(verdict(line), line).toBe("run");
    }
  });

  it("Guide refuses every acting command and allows ink", () => {
    for (const line of ["click 1 1", 'type "x"', "press enter", 'open "Notes"', "press #1", "hold shift", "scroll 1 1 0 5"]) {
      expect(gate(line, { mode: "guide", element: button("OK") }).decision.verdict, line).toBe("refuse");
    }
    for (const line of ['point 1 2 "here"', "arrow 1 2 3 4", "highlight 1 2 3 4", 'say "Click Apply"', "done"]) {
      expect(gate(line, { mode: "guide" }).decision.verdict, line).toBe("run");
    }
  });

  it("Dry-run marks acting commands, keeps refusals, leaves ink alone", () => {
    expect(gate("click 1 1", { mode: "dry-run" })).toEqual({ decision: { verdict: "run" }, dryRun: true });
    expect(gate("press #1", { mode: "dry-run", element: button("Send") }).dryRun).toBe(true);
    expect(gate("press #1", { mode: "dry-run", element: button("Send") }).decision.verdict).toBe("confirm");
    expect(gate("press cmd+shift+q", { mode: "dry-run" })).toMatchObject({ decision: { verdict: "refuse" }, dryRun: false });
    expect(gate("circle 1 2 3", { mode: "dry-run" }).dryRun).toBe(false);
  });

  it("asks before sending", () => {
    const slack = observation({ app: { name: "Slack", bundleId: "com.tinyspeck.slackmacgap" }, focused: { role: "AXTextArea", label: "Message #general" } });
    expect(verdict("press enter", { observation: slack })).toBe("confirm:send");
    expect(verdict("press cmd+enter", { observation: observation({ window: { title: "New Message", index: 0 } }) })).toBe("confirm:send");
    expect(verdict("press shift+enter", { observation: slack })).toBe("run");
    expect(verdict("press #2", { element: button("Send") })).toBe("confirm:send");
    expect(verdict("press #2", { element: button("Reply all") })).toBe("confirm:send");
    expect(verdict('type "hi\\nthere"', { observation: slack })).toBe("confirm:send");
    expect(verdict("press enter")).toBe("run");
    expect(verdict("press #2", { element: button("Cancel") })).toBe("run");
  });

  it("asks before deleting", () => {
    expect(verdict("press #1", { element: button("Delete message") })).toBe("confirm:delete");
    expect(verdict("press #1", { element: button("Move to Trash") })).toBe("confirm:delete");
    expect(verdict("press shift+delete")).toBe("confirm:delete");
    expect(verdict("press cmd+backspace")).toBe("confirm:delete");
    expect(verdict("press delete", { observation: observation({ focused: { role: "AXList", label: "Files" } }) })).toBe("confirm:delete");
    expect(verdict("press backspace")).toBe("run");
    expect(verdict("press #1", { element: button("Don't delete") })).toBe("run");
  });

  it("asks before paying", () => {
    expect(verdict("press #1", { element: button("Place your order") })).toBe("confirm:pay");
    expect(verdict("press #1", { element: button("Buy now") })).toBe("confirm:pay");
    expect(verdict("press #1", { element: button("Subscribe") })).toBe("confirm:pay");
    expect(verdict('type #1 "4111 1111 1111 1111"', { element: { path: "c", role: "AXTextField", label: "Card number" } })).toBe("confirm:pay");
  });

  it("asks before typing credentials", () => {
    expect(verdict('type #1 "hunter2"', { element: { path: "pw", role: "AXSecureTextField", label: "Password", secure: true } })).toBe("confirm:credentials");
    expect(verdict('type "hunter2"', { observation: observation({ focused: { role: "AXTextField", label: "Password", secure: true } }) })).toBe("confirm:credentials");
    expect(verdict('type #1 "x"', { element: { path: "k", role: "AXTextField", label: "API key" } })).toBe("confirm:credentials");
  });

  it("asks for every action in terminals and system settings", () => {
    expect(verdict('type "ls"', { observation: observation({ app: { name: "Terminal", bundleId: "com.apple.Terminal" } }) })).toBe("confirm:system");
    expect(verdict("click 1 1", { observation: observation({ app: { name: "System Settings", bundleId: "com.apple.systempreferences" } }) })).toBe("confirm:system");
    expect(verdict("click 1 1", { platform: "windows", observation: observation({ app: { name: "Windows PowerShell", bundleId: "powershell" } }) })).toBe("confirm:system");
    expect(verdict("press enter", { platform: "windows", observation: observation({ app: { name: "Explorer", bundleId: "explorer" }, window: { title: "Run", index: 0 } }) })).toBe("confirm:system");
    expect(verdict('open "Terminal"')).toBe("confirm:system");
  });

  it("never touches password managers, security windows, or other schemes", () => {
    expect(verdict("click 1 1", { observation: observation({ app: { name: "1Password", bundleId: "com.1password.1password" } }) })).toBe("refuse");
    expect(verdict("click 1 1", { platform: "windows", observation: observation({ app: { name: "Explorer", bundleId: "explorer" }, window: { title: "Credential Manager", index: 0 } }) })).toBe("refuse");
    expect(verdict('open "file:///etc/passwd"')).toBe("refuse");
    expect(verdict('open "Bitwarden"')).toBe("refuse");
  });

  it("refuses HUMAN_CHECK screens: CAPTCHAs, 2FA and verification codes", () => {
    expect(verdict("press #1", { element: button("I'm not a robot") })).toBe("refuse");
    expect(verdict('type #1 "123456"', { element: { path: "c", role: "AXTextField", label: "Verification code" } })).toBe("refuse");
    expect(verdict('type "123456"', { observation: observation({ focused: { role: "AXTextField", label: "Enter your 2FA code" } }) })).toBe("refuse");
    const page = observation({ window: { title: "Two-factor authentication", index: 0 }, focused: { role: "AXTextField" } });
    expect(verdict("click 100 100", { observation: page })).toBe("refuse");
    expect(verdict('type "123456"', { observation: page })).toBe("refuse");
    expect(verdict("scroll 1 1 0 120", { observation: page })).toBe("run");
  });

  it("refuses keys that sign out, lock or force quit, per platform", () => {
    expect(verdict("press cmd+shift+q")).toBe("refuse");
    expect(verdict("press cmd+alt+escape")).toBe("refuse");
    expect(verdict("press win+l", { platform: "windows" })).toBe("refuse");
    expect(verdict("press ctrl+alt+delete", { platform: "windows" })).toBe("refuse");
    expect(verdict("press cmd+q")).toBe("confirm:other");
    expect(verdict("press ctrl+w", { platform: "windows" })).toBe("confirm:other");
    expect(verdict("press alt+f4", { platform: "windows" })).toBe("confirm:other");
    expect(verdict("press win+r", { platform: "windows" })).toBe("confirm:other");
    expect(riskyKeys(["cmd", "l"], "macos")).toBeNull();
    expect(riskyKeys(["cmd", "l"], "linux")).toEqual({ refuse: true, why: "locks the computer" });
  });

  it("describes what it asks about", () => {
    const { decision } = gate("press #3", { element: button("Send"), observation: observation({ app: { name: "Mail", bundleId: "com.apple.mail" } }) });
    expect(decision).toMatchObject({ verdict: "confirm", risk: "send", summary: 'press #3 (axbutton “Send”) in Mail'.replace("axbutton", "button") });
  });
});
