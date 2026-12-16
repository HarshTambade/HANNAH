# HANNAH Pilot

Talk (or type), and HANNAH acts on your screen. Pilot is HANNAH's screen agent on the desktop app (Windows, macOS, Linux). Types and interfaces: `client/src/services/pilot/protocol.ts`. Design credits: see `NOTICE.md`.

## How it works

1. **Instant commands first.** "scroll down", "next tab", "zoom in", "press ctrl+t", "click", "type hello", "open Notepad", "again", "a little more" run in about a millisecond with no model call, through the same safety gate and mode as everything else.
2. **Otherwise the planner streams command lines.** The server's planner model sees the newest frame, the target app's numbered accessibility elements and the request, and writes one command per line. Each line is parsed, gated and run the moment it is complete, while the model is still writing the next one.
3. **Quick judgments go to the decision lane** (is this speech for me, is the step done, is this risky, is the plan stale): a small structured-output call, or an offline heuristic.
4. **Every line passes the safety gate** (the existing permission policy): sending, deleting, paying and credentials ask first with a countdown pill (Cancel / Now); everything else runs. HUMAN_CHECK screens (captcha, 2FA) are never acted on.
5. **Fresh observations close the loop**: after acting, Pilot observes again and the planner continues until it writes `done`.

## Command grammar

```
move X Y            click X Y [left|right|middle] [xN]     double X Y
drag X1 Y1 X2 Y2    scroll X Y DX DY                        type "text"
press KEY[+KEY]     hold KEY | release KEY                  wait MS
hold mouse [left|right|middle] | release mouse [button]
inspect X Y W H     say "short spoken reply"                done "summary"
task add "..." | task activate ID | task done ID | note "..."
press #N            type #N "text"      focus #N             (accessibility element N)
open "Notepad"      open "Downloads"    open "https://example.com"   open "mailto:a@b.c?subject=Hi"
point X Y ["label"] | point #N ["label"]                     (Guide: show, never act)
circle X Y R        arrow X1 Y1 X2 Y2   highlight X Y W H    clear
```

Coordinates are screenshot pixels; the host maps them to screen points (DPI and multi-display aware). Strings use double quotes with `\"` and `\\` escapes. Unknown or malformed lines run nothing and are reported back to the planner.

## Modes

| Mode | What it does | Your pointer | When you touch the mouse or keyboard |
|---|---|---|---|
| Dry-run | Plans and shows the target. Posts nothing. | untouched | the current command stops |
| Background (default) | Acts through accessibility (press, focus, set text) in the target app; another app can stay in front. Falls back to input for that app only. | never moves | nothing |
| Drive | Real mouse and keyboard. Needs "Allow Drive mode" in Settings. | moves | you take over: it stops and releases held keys and buttons |
| Guide | Answers "how do I…?", flies the companion to the spot and can circle, highlight or draw an arrow. Refuses every acting command. | never moves | nothing |

**Esc twice** within one second stops everything in every mode.

## Live mode (preview)

One realtime model (OpenAI Realtime or Gemini Live, via short-lived tokens the HANNAH server mints) hears you continuously, sees about one frame a second while you talk and acts through tools: `act` (command lines), `find` (accessibility first), `check` (decision lane), `say`, `task` (hands longer work to the planner). Same gate, same modes, same Esc twice.

## Voice

Push to talk: hold **Ctrl+Space** (Ctrl+Shift+Space where Ctrl+Space switches input source); configurable. Speech-to-text uses the configured provider, or **local Whisper** on a loopback address only (`127.0.0.1`/`::1`, no redirects, no proxy, no key). `stt_language` (ISO 639-1) helps short clips. Spoken replies are off by default and, when on, use the device's own voice; the talk shortcut or Esc stops speech at once.

## What leaves your computer

Before the first frame is sent, Pilot says once: "HANNAH sends your screen, your voice and the text of the app you are using to <provider> while Pilot is running." While connected, the status line shows "Screen → <provider>". **Private mode** shares one app: frames outside its windows are blacked out and accessibility reads that app only. Password fields are never read or sent. Timings stay on this device.

## Six clocks

Every action records observation, transport, inference, dispatch, app response and feedback time, locally. Settings → Pilot → Recent runs shows the table.

## Per-app notes

Instructions for one app only ("In Mail, sign emails 'Best, Sam'"), sent only while that app is the target or in front; never turn confirmations off. Up to 10 apps, 5 notes each.

## Use Pilot from other agents (MCP)

The desktop app serves MCP on `127.0.0.1` with a bearer token (Settings → Pilot → MCP), and over stdio through `hannah-pilot-mcp`. Tools: `hannah_observe`, `hannah_run_task`, `hannah_task_status`, `hannah_tasks`, `hannah_act`, `hannah_decide`, `hannah_stop`, `hannah_set_mode`. Everything goes through the same gate and mode.
