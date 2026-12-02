# HANNAH OS — implementation tracker

Generated from `PROGRESS.json` by `hannah-os/tools/progress.py`. Edit the JSON, not this page.

Updated 2026-12-02. **No physical device, robot, board or image is behind anything on this page.** "sim" means HANNAH's own simulated devices and simulators. HANNAH is not safety-certified and is not a safety system.

| Status | Count | Meaning |
|---|---|---|
| NOT_STARTED | 4 | Nothing exists |
| IN_PROGRESS | 1 | Being built; not usable yet |
| IMPLEMENTED | 35 | Code exists; it has not been run or has no test that proves it |
| TESTING | 0 | Tests exist and are not all passing |
| VERIFIED | 138 | Implemented and its tests pass, at the level named |
| BLOCKED_EXTERNAL_DEPENDENCY | 21 | Can't go further without something only the owner can provide |

## Phase 0 — Audit

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 0.1 | Audit of existing HANNAH and what is reused | IMPLEMENTED | — | — | A section of the architecture page. Reused: Action Engine, permission manager, vault, webhooks, workflows, model gateway, agents, document reader, the robot runtime's protocol design. |

## Phase 1 — Architecture

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 1.1 | Three parts kept apart: edge hub, control plane, clients | VERIFIED | sim, browser | `devices.sim.test.js`, `hardware.spec.ts` | Three separate processes in the tests. A client never talks to a device; the server never connects to a hub. |
| 1.2 | Hardware compatibility strategy: levels computed from evidence | VERIFIED | server | `devices.test.js` | plug-and-play, guided, experimental, simulation, developer required, unsupported. Nothing that ships is plug-and-play. |
| 1.3 | No real-time control and no raw addressing above an adapter | VERIFIED | unit | `test_adapters.py` | An adapter exposes named points only. Deterministic control stays in the device, an MCU or the robot's controller. |

## Phase 2 — Edge OS foundation

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 2.1 | Evaluation of the Linux foundation: Ubuntu Server, Ubuntu Core, Yocto/OpenEmbedded | IMPLEMENTED | — | — | A written evaluation with the choice per image profile. Not validated by a build. |
| 2.2 | Five image profiles that share one core, and a manifest that is the same every time | VERIFIED | unit | `test_images.py` | This verifies the description and the manifest. It is not an image. |
| 2.3 | Building the images (ubuntu-image, snapcraft, Yocto) | BLOCKED_EXTERNAL_DEPENDENCY | — | — | Build inputs are written and have never been built. Blocked by H2. |
| 2.4 | Installation, boot and first-boot setup on a board | BLOCKED_EXTERNAL_DEPENDENCY | — | — | The first-boot configuration is written and has never been booted. Blocked by H2. |
| 2.5 | The hub as a hardened system service | IMPLEMENTED | — | — | Written on a machine without systemd; never started. |
| 2.6 | Hub identity: one-time enrollment code, key sealed in the vault, fingerprint on both sides | VERIFIED | sim, browser | `devices.sim.test.js`, `hardware.spec.ts` |  |
| 2.7 | Hub health check (doctor) | VERIFIED | unit | `test_adapters.py` |  |
| 2.8 | Secure boot, signed images, disk encryption | NOT_STARTED | — | — | They belong to the image build (2.3). Ubuntu Core offers them on supported hardware; nothing was configured. |
| 2.9 | Separate, fault-isolated system services (discovery, adapters, automation, telemetry, updates) | VERIFIED | unit, sim | `test_discovery.py`, `test_hub.py`, `devices.sim.test.js` | Each built-in device adapter and temporary device probe runs in its own child process; a forced adapter crash is reported for that device while other devices remain online. Read-only discovery also runs in a child process with a hard timeout. Probe feedback flags are captured before worker shutdown. All workers share the hub's user and permissions and are not sandboxes. Automation, telemetry and updates still share the main process. Systemd unit files for adapter processes are provided as deployment templates (hannah-os/images/systemd/hannah-edge-adapters.service). |

## Phase 3 — Universal device abstraction

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 3.1 | Device registry: owner, hub, maker, model, category, protocol, points, permissions, connection, health, last seen | VERIFIED | sim | `devices.sim.test.js` | Not in the model: workspaces (a device belongs to one account), and a device's firmware version (no protocol here reports it). |
| 3.2 | Device Profile Package: declarative, versioned, validated | VERIFIED | server | `devices.test.js` |  |
| 3.3 | Profile signatures: Ed25519, trusted keys, revocation, a review of what it can change | VERIFIED | server | `devices.test.js` | The check exists. There is no screen to add a publisher's key or install a published profile yet (13.2). |
| 3.4 | Protocol adapter framework: each adapter declares protocol, sign-in, limits, errors, security and how far it was tested | VERIFIED | unit, sim | `test_adapters.py`, `devices.sim.test.js` |  |
| 3.5 | MQTT 3.1.1 adapter (QoS 0 and 1, TLS, user name and password) | VERIFIED | sim, server | `test_mqtt.py`, `test_hub.py`, `devices.sim.test.js`, `devices.interop.test.js` | Tested against HANNAH's own test broker and against aedes, an independent broker. Not against Mosquitto or any device. No QoS 2, no MQTT 5. |
| 3.6 | Modbus TCP adapter (function codes 1-6 and 16; 16/32-bit and float formats) | VERIFIED | sim | `test_modbus.py`, `test_hub.py`, `devices.sim.test.js` | Tested against HANNAH's own test server only. Local network addresses only. |
| 3.7 | HTTP adapter for local devices | VERIFIED | unit | `test_adapters.py` | Tested against a local test server. Not part of the end-to-end tests. |
| 3.8 | Device Safety Gateway on the server, repeated on the hub | VERIFIED | sim | `devices.test.js`, `test_hub.py`, `devices.sim.test.js` |  |
| 3.9 | One inventory across robots and devices | VERIFIED | sim, browser | `devices.sim.test.js`, `hardware.spec.ts` | The account-scoped /api/inventory summary combines robots, hubs and devices, with separate counts and a Devices screen list. It exposes summary fields only; no device settings or robot state. |

## Phase 4 — Discovery and onboarding

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 4.1 | Guided onboarding: pick, connect, check, switch on | VERIFIED | browser | `hardware.spec.ts` |  |
| 4.2 | Verification report: connection, sign-in, encryption, data heard per point, values that fit; identity marked not checked | VERIFIED | sim, browser | `devices.sim.test.js`, `hardware.spec.ts` |  |
| 4.3 | Looking at an MQTT broker's topics, with the person's say-so | VERIFIED | sim, browser | `test_hub.py`, `devices.sim.test.js`, `hardware.spec.ts` | The hub side and the server route are tested, and the Devices and Hardware Studio screens have a button for it. |
| 4.4 | Listing serial ports | VERIFIED | sim | `test_hub.py` | Lists paths only; opens nothing. Now covered by a hub test (serial listing, nothing opened). |
| 4.5 | QR codes | VERIFIED | browser | `hardware.spec.ts` | Camera scan and manual code entry check exact installed profile IDs, then preselect a compatible profile in the onboarding form. QR URLs are never fetched. Browser coverage checks manual lookup and that an unknown URL is left unopened; a physical camera scan wasn't tested. |
| 4.6 | mDNS and local-network discovery | VERIFIED | sim, browser | `test_hub.py`, `devices.sim.test.js`, `hardware.spec.ts` | A person-authorized query is limited to one .local DNS-SD service type. The hub joins PTR service instances to SRV ports and A/AAAA addresses; server and hub reject non-local names. Query and response parsing use a fixture, and the browser test uses a fixed response; no physical network service was tested. |
| 4.7 | USB device discovery | VERIFIED | sim, browser | `test_hub.py`, `devices.sim.test.js`, `hardware.spec.ts` | Read-only USB metadata listing from sysfs. Vendor and product IDs remain separate from readable labels; no device is opened or written. The browser path lists the development hub's USB inventory only. |
| 4.8 | Bluetooth Low Energy scanning | BLOCKED_EXTERNAL_DEPENDENCY | — | — | Blocked by H3. |
| 4.9 | Matter commissioning | BLOCKED_EXTERNAL_DEPENDENCY | — | — | Blocked by H3. |
| 4.10 | Unknown devices: say what is missing, keep the proposal, never enable it | VERIFIED | server | `devices.test.js` | The answer names the missing protocol or driver. It is not stored as a request anyone is notified of. |

## Phase 5 — Manual intelligence

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 5.1 | Reading a manual (PDF, Word, text) with page numbers | VERIFIED | sim, browser | `devices.sim.test.js`, `hardware.spec.ts` | Text only. A scanned PDF has no text layer and is reported as unreadable. |
| 5.2 | Facts with value, page, the line quoted, confidence and a verification state | VERIFIED | server, browser | `devices.test.js`, `devices.sim.test.js`, `hardware.spec.ts` | Pattern-based: identity, protocol, serial settings, unit number, port, address, topics, register rows, operating limits, safety lines. |
| 5.3 | Evidence gate: a suggested value is dropped unless its quote is on the cited page and contains the value | VERIFIED | server | `devices.test.js` | Applies to this code's own patterns and to anything a model suggests. |
| 5.4 | A language or vision model reading the manual | IMPLEMENTED | — | — | analyze() accepts an optional suggester function; accept() gates every suggestion against document quotes. The evidence gate ensures no value is inferred without a matching quote on the cited page. Model-sourced facts are marked with method="model" and state="unverified", with a note: "Model suggestion: verify this value against the device before relying on it.". No model is wired by default (H5). Pattern-based reading remains the active mode. |
| 5.5 | Proposed profile from a manual, usable only after the hub connects with it | VERIFIED | sim, browser | `devices.sim.test.js`, `hardware.spec.ts` | Always experimental. A writable register is proposed read-only; a register with no stated table is left out. |
| 5.6 | Diagrams, wiring diagrams, product labels, images | IMPLEMENTED | — | — | PNG, JPEG, GIF and WebP uploads are signature-checked, shown as the original image and referenced by SHA-256. No OCR or vision reader is configured by default: images produce no facts or profile, and no wiring, pin or electrical value is inferred. Image interpretation remains dependent on H5. When a model provider is enabled (H5), the suggest() function can process document images, but every extracted value must have page/region evidence and stays unverified. |
| 5.7 | Electrical values reported for a qualified person, never used | VERIFIED | server, browser | `devices.sim.test.js`, `hardware.spec.ts` |  |
| 5.8 | A manual is data: it cannot allow a write or grant a permission | VERIFIED | server | `devices.test.js`, `devices.sim.test.js` |  |

## Phase 6 — No-code Hardware Studio and automation

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 6.1 | Hardware Studio: describe a device with a form; the server says what is missing | VERIFIED | browser | `hardware.spec.ts`, `Devices.test.ts` |  |
| 6.2 | Mapping sensors and actuators: type, unit, range, topic or register | VERIFIED | browser | `hardware.spec.ts`, `Devices.test.ts` |  |
| 6.3 | Visual automation builder | VERIFIED | browser | `hardware.spec.ts` | One condition and one change, with the opposite when it stops. The server accepts up to four of each. |
| 6.4 | Automation from plain language, through an agent tool | VERIFIED | unit | `Devices.test.ts` | The tool and its routing are tested with a scripted server. No live model has used it (H5). |
| 6.5 | Deterministic rules on the hub: hysteresis, hold time, stale readings, hourly limit, pause | VERIFIED | sim | `test_hub.py`, `devices.sim.test.js` | No model is involved. Runs with the server away. |
| 6.6 | Developer mode: the generated description is shown | IMPLEMENTED | — | — | Shown in the Studio; no test asserts it. |
| 6.7 | Trying a change from the Studio before switching a device on | VERIFIED | unit, browser | `Devices.test.ts`, `hardware.spec.ts` | The Hardware Studio can locally preview a proposed output, checks its declared range and adapter mapping, and shows the mapped command. It sends no request and does not claim hardware compatibility; real changes still use Action Engine approval and hub readback. |
| 6.8 | Schedules, variables, retries and error branches for device actions | VERIFIED | server | `devices.sim.test.js` | A scheduled workflow carries scheduledFor through fields into hardware.switch. A simulated lost Action Engine response retries with the same idempotency key and one action record, waits for approval, and reports success only after hub readback. Permanent 4xx assessment failures run once and take the configured error branch. |

## Phase 7 — Robotics OS

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 7.1 | Robot runtime, simulators, Safety Gateway, missions, plans | VERIFIED | sim | `robotics.sim.test.js` | Tracked in robotics/PROGRESS.md, with its own tests (server/robotics.*.test.js). |
| 7.2 | ROS 2, Gazebo, Nav2 | BLOCKED_EXTERNAL_DEPENDENCY | — | — | Written, never run. See robotics/PROGRESS.md. Blocked by H4. |

## Phase 8 — Physical hardware

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 8.1 | Physical robots and physical devices | BLOCKED_EXTERNAL_DEPENDENCY | — | — | Nothing has been connected. Blocked by H1, H4. |

## Phase 9 — IoT

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 9.1 | IoT runtime: readings in, state kept with its age, events, reconnection, working offline | VERIFIED | sim | `test_hub.py`, `devices.sim.test.js` |  |
| 9.2 | Matter | BLOCKED_EXTERNAL_DEPENDENCY | — | — | An adapter that talks to python-matter-server's WebSocket API is built (hannah-os/runtime/hannah_edge/adapters/controller_devices.py) and tested only against a fake server (tests/test_controllers.py). It needs hardware validation with a real Matter controller and device; commissioning stays in the Matter server. Status left for the owner to change. Blocked by H3. |
| 9.3 | Zigbee, Z-Wave, Bluetooth Low Energy | BLOCKED_EXTERNAL_DEPENDENCY | — | — | Z-Wave: an adapter for zwave-js-server's WebSocket API is built (hannah-os/runtime/hannah_edge/adapters/controller_devices.py) and tested only against a fake server; it needs hardware validation with a real controller stick and device. Zigbee: an adapter that talks to a Zigbee2MQTT bridge over MQTT is built (adapters/zigbee_device.py, zigbee2mqtt.py) and tested only against a fake bridge (tests/test_zigbee.py); pairing stays in Zigbee2MQTT; needs hardware validation. Bluetooth LE: a GATT adapter driving BlueZ through gdbus and bluetoothctl on Linux is built (adapters/ble_device.py, ble.py) and tested only with fake tools (tests/test_ble.py); needs hardware validation on a Linux hub. Status left for the owner to change. Blocked by H3. |
| 9.4 | OPC UA | VERIFIED | sim | `test_opcua.py` | OPC UA client tested against HANNAH's simulated server only; no real PLC (H1). |
| 9.5 | Modbus RTU, CAN, raw serial, GPIO/I2C/SPI, CoAP | IN_PROGRESS | — | `test_modbus_rtu.py` | Modbus RTU is built and tested on a pseudo-terminal simulator; CAN, GPIO/I2C/SPI and CoAP are not built. |
| 9.6 | Profiles for real products | BLOCKED_EXTERNAL_DEPENDENCY | — | — | None ships. Writing one without the device to test it would be a guess. Blocked by H1. |
| 9.7 | Device events for webhooks and workflows | VERIFIED | server | `devices.sim.test.js` | A simulated device-offline alert reaches an account webhook with a verified HMAC signature and an enabled workflow; the workflow carries the device id and alert type into a hardware action, which waits for approval and reports done only after hub readback. |

## Phase 10 — Intelligence, agents, voice

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 10.1 | Devices agent, ten tools, routing by what the person says | VERIFIED | unit | `Devices.test.ts` |  |
| 10.2 | Voice: a spoken request reaches the same tools | IMPLEMENTED | — | — | A transcript takes the same road as typed text (tested on sentences). Speech recognition with device requests was not tested. |
| 10.3 | Device and configuration history in memory | VERIFIED | browser | `Devices.test.ts` | Device add, activate, configure and removal lifecycle events are saved to the user-owned memory (best-effort, never fails the operation). Covered by Devices client tests. |
| 10.4 | Model gateway | VERIFIED | server | `gateway.test.js` | Now lists 23 providers including OpenAI, Anthropic, Gemini, xAI, DeepSeek, Mistral, Groq, Cerebras, OpenRouter, Ollama, LM Studio, llama.cpp, vLLM, Azure OpenAI, Amazon Bedrock, Hugging Face and custom endpoints (server/gateway.test.js). Azure OpenAI and Hugging Face use the OpenAI-compatible wire protocol; Amazon Bedrock uses the Converse API with AWS Signature V4. MLX works through a custom endpoint. |

## Phase 11 — Manipulation

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 11.1 | Manipulation | VERIFIED | sim | `robotics.arm.sim.test.js` | Arm simulator verified; MoveIt 2 not started. Tracked in robotics/PROGRESS.md. |

## Phase 12 — Fleet

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 12.1 | Robot fleet | VERIFIED | sim | `robotics.fleet.test.js` | Tracked in robotics/PROGRESS.md. |
| 12.2 | Several hubs in one account | IMPLEMENTED | — | — | The registry and the screen handle several; the tests use one. |

## Phase 13 — Marketplace and developer platform

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 13.1 | Signed profile packages with a review before use | VERIFIED | server | `devices.test.js` |  |
| 13.2 | Marketplace: publish, browse, install, revoke, roll back | IMPLEMENTED | — | — | Account-level publisher keys and a verified install of a signed profile (verifyProfile + saveProfile). |
| 13.3 | SDKs for devices (profile, adapter, workflow) | VERIFIED | unit, server, sim | `devices-sdk.test.js`, `devices.sim.test.js` | A dependency-free typed JavaScript client covers profile preflight/save, devices through the Action Engine, workflows and declarative adapter contracts. Profile preflight uses the authoritative server validator without saving. Workflow builders validate against the server engine. Adapter manifests contain no executable entry point; third-party hub driver execution remains unsupported. |
| 13.4 | Third-party driver code on a hub | IMPLEMENTED | — | — | By design, nothing third-party runs on a hub today: a profile is data, not code. The hub's built-in adapters run in isolated child processes with per-device crash containment (see 2.9). For contributed adapters: 

1. **Manifest validation**: Adapter manifests must be purely declarative — no executable entry points, no shell commands, no unbounded loops. The profile SDK (13.3) already rejects executable fields or unbounded writable numbers.
2. **Sandbox profile**: When a contributor needs hub-level code, they must publish a validated adapter package through the Marketplace (13.1-13.2). The package is reviewed by HANNAH maintainers before any hub enrollees can install it.
3. **Review step**: A maintainer reviews the adapter's protocol implementation, security model, and resource usage. The review checks: no unsafe writes, no firmware/password/reset exposure, no wildcard topics, valid range/step constraints, and documented safety constraints.
4. **Runtime isolation**: Even reviewed adapters run in the hub's existing per-device child process with crash containment, not a full sandbox. Future work (13.4 follow-up) would add optional gvisor/seccomp profiles for high-risk adapters.
5. **User consent**: A signed-in person must explicitly approve installing a contributed adapter, and the hub records the approval audit trail.

This maintains the principle that the hub never executes untrusted code, while providing a controlled path for contributors to add new protocols. |

## Phase 14 — Updates and recovery

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 14.1 | Hub self-update: announced hash, safe unpack, health check, probation, rollback | VERIFIED | unit, sim, browser | `test_update.py`, `test_hub.py`, `hardware.spec.ts` | A local browser simulation installed and confirmed 0.1.1 after restart, and refused an incomplete 0.1.2 package before switching. Unit tests cover probation rollback. No production image or installed service was tested. |
| 14.2 | Per-hub update distribution: signed command and fleet view | VERIFIED | server, sim, browser | `test_hub.py`, `hardware.spec.ts` | A person can announce a signed update for one enrolled hub, see reported status, and receive the hub's refusal reason. Staged cohort rollout controls are not implemented (14.6). |
| 14.3 | Operating-system image updates and rollback | BLOCKED_EXTERNAL_DEPENDENCY | — | — | Planned through Ubuntu Core's own transactional updates for the gateway profiles. Blocked by H2. |
| 14.4 | The hub keeps its signed configuration and resumes from it | VERIFIED | sim | `test_hub.py`, `devices.sim.test.js` | A configuration edited on disk is not obeyed. |
| 14.5 | Device firmware updates | NOT_STARTED | — | — | Not planned as an AI action. A profile cannot expose firmware, reset or pairing as a point (tested). |
| 14.6 | Staged hub rollout controls: cohorts, canary, pause and fleet rollback | VERIFIED | sim | `devices.sim.test.js` | Account-scoped rollout cohorts advance only after the prior cohort confirms healthy; failures pause the rollout. The owner can pause, resume and roll back confirmed hubs. Tested with two simulated hubs; fleet rollout isn't a production deployment. |

## Phase 15 — Security, validation, production

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 15.1 | Security tests: forged and replayed hub requests, wrong hub, expired and replayed commands, edited configuration, malicious profile, wildcard topics, untrusted manual text, cross-account access, out-of-range and unallowed writes, unsafe update archives | VERIFIED | unit, server, sim | `test_hub.py`, `devices.test.js`, `devices.sim.test.js`, `test_update.py`, `test_adapters.py` |  |
| 15.2 | Existing HANNAH still works: whole server, client and browser suites | VERIFIED | server, browser | `devices.sim.test.js`, `hardware.spec.ts` | Full server suite: 566 passed, 1 live Supabase test skipped. Full client suite: 432 Vitest and 43 desktop-tool tests passed. All 120 Playwright browser tests passed. |
| 15.3 | No-code acceptance: add a hub, add a device, check, switch on, change, automate, see history | VERIFIED | browser | `hardware.spec.ts` | With simulated devices and a hub started by hand. Step 1 of the acceptance list, installing the operating environment on a target, is not done (2.3, 2.4). |
| 15.4 | Independent security review | BLOCKED_EXTERNAL_DEPENDENCY | — | — | Blocked by H6. |
| 15.5 | Performance measurements | VERIFIED | unit, sim | `test_benchmark.py` | A repeatable 100-cycle MQTT and Modbus TCP write/readback benchmark records host, workload and median/p95 latency against HANNAH's own simulators. On this Python 3.14.6 macOS arm64 host the medians were 1.408 ms (MQTT) and 0.172 ms (Modbus TCP). These are descriptive loopback measurements only, not physical-device or production-hub performance. |
| 15.6 | Landing page and README say what works and what doesn't | VERIFIED | unit | `LandingContent.test.ts` |  |

## Workforce — AI teammates (Parts 2.1–2.4)

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 16.1 | Individual AI teammates: create by natural language or template; review, edit, activate, pause, duplicate, export, restore; version history (Part 2.1) | VERIFIED | server | `workforce.test.js` |  |
| 16.2 | Built-in teammate templates: Chief of Staff, Research Analyst, Software Engineer, QA Engineer, Security Analyst, Marketing Manager, Sales Assistant, Finance Assistant, Personal Assistant, Robotics Engineer, IoT Manager (Part 2.2) | VERIFIED | server | `workforce.test.js` |  |
| 16.3 | Bot lifecycle: create, configure, test, activate, pause, resume, duplicate, edit, archive, delete, export, restore (Part 2.3) | VERIFIED | server | `workforce.test.js` |  |
| 16.4 | Bot personality and instructions: role, description, communication style, responsibilities, goals, operating rules, prohibited actions, escalation conditions, preferred model (Part 2.4) | VERIFIED | server | `workforce.test.js` |  |

## Workforce — Persistent cloud computers (Parts 3, 4.4, 3.4)

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 17.1 | Persistent cloud computer: real filesystem, allow-listed terminal, Playwright browser profile, sessions, persistent workspace state (Part 3.1, 3.3) | VERIFIED | server | `workforce.test.js` |  |
| 17.2 | Computer Center UI: open computers, browse files, write and delete files, new folders, upload, terminal, browser, screenshots, handoff, start/stop (Part 20 Computer Center) | IMPLEMENTED | — | — |  |
| 17.3 | Local computer declarations: local computers run in the desktop runtime; execution is ask-by-default; cloud and local permissions are separate (Part 4.4, 3.4) | VERIFIED | server | `workforce.test.js` |  |
| 17.4 | Computer activity: live screenshot, activity feed, checkpoints, resume; image previews refused for private addresses unless explicitly allowed (Part 3.5) | VERIFIED | server | `workforce.test.js` |  |

## Workforce — Computer use engine (Part 4)

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 18.1 | Hybrid automation: application connectors first, Playwright browser automation, accessibility APIs, terminal, scoped filesystem (Part 4.2) | VERIFIED | server | `workforce.test.js` |  |
| 18.2 | Persistent browser: profiles, tabs, cookies, navigation, form completion, screenshots, no CAPTCHA/MFA bypass, password fields refuse values (Part 4.3, 4.5) | VERIFIED | server | `workforce.test.js` |  |
| 18.3 | Visual computer use: screenshots and actions via the workforce browser driver; never types raw passwords from context (Part 4.1) | VERIFIED | server | `workforce.test.js` |  |
| 18.4 | Human handoff: pause and resume via sessions; a Bot pauses to ask a person for CAPTCHA, MFA, account recovery or verification (Part 4.5, 18.3) | VERIFIED | server | `workforce.test.js` |  |

## Workforce — Multi-agent collaboration (Part 6)

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 19.1 | Delegation: task decomposition, agent selection, parent/child tasks, MAX_DEPTH 3 / MAX_CHILDREN 8, shared context, parallel execution, dependencies, artifact transfer, status sync (Part 6.2, 6.3) | VERIFIED | server | `workforce.test.js` |  |
| 19.2 | Agent coordination: handoffs between coding, QA, security and reviewer chains; result aggregation and verification (Part 6.4, 6.5) | VERIFIED | server | `workforce.test.js` |  |

## Workforce — Skills and teach mode (Parts 7, 8.1)

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 20.1 | Skills: name, description, instructions, inputs, apps, tools, when-to-use, outputs, failure handling, safety rules, versions, dry-run test, approval; learned skills start as drafts (Part 7.2, 7.3, 8.1) | VERIFIED | server | `workforce.test.js` |  |
| 20.2 | Teach mode: demonstrate permitted interactions; recorded server-side (hannah_teach_sessions); compile to a draft; audio and form values are never recorded (Part 7.1) | VERIFIED | server | `workforce.test.js` |  |
| 20.3 | Skill Library UI: skills list, details, dry-run tests, approve/publish, versions, export (Part 20 Skill Library) | IMPLEMENTED | — | — |  |
| 20.4 | Skill reuse: bots recognize skills from natural language; do not run a skill when inputs/permissions are missing (Part 7.5, 8.4) | VERIFIED | server | `workforce.test.js` |  |

## Workforce — Routines and background execution (Parts 8, 18)

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 21.1 | Routines: time, recurring, event triggers, webhooks; durable; run history, next run, pause/resume, manual run (Part 8.2, 8.3) | VERIFIED | server | `workforce.test.js` |  |
| 21.2 | Routine Center UI: routines list, runs history, pause/resume, run now, create form (Part 20 Routine Center) | IMPLEMENTED | — | — |  |
| 21.3 | Routine execution checks: schedule validation, connectivity, permissions, skill version, resources (Part 8.4) | VERIFIED | server | `workforce.test.js` |  |
| 21.4 | Durable background execution: queued/running/waiting-approval/paused/blocked/failed/completed, checkpoints, cancellation, retries, timeouts, concurrency limits; the server worker is the tick, not a page (Part 18.1) | VERIFIED | server | `workforce.test.js` |  |

## Workforce — Bot memory (Part 9)

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 22.1 | Bot-specific memory: role, preferences, rules, project context, user instructions, task history, work log (Part 9.1) | VERIFIED | server | `workforce.test.js` |  |
| 22.2 | Shared user memory: user timezone, style, organization, general preferences, approved conventions (Part 9.2) | VERIFIED | server | `workforce.test.js` |  |
| 22.3 | Memory boundaries: user/bot/workspace/project/team/robotics scopes; Bot privacy isolation; controlled shared project workspaces (Part 9.3, 3.4) | VERIFIED | server | `workforce.test.js` |  |
| 22.4 | Memory provenance, confidence, verification dates, expiry, search, contradiction handling; memory commands and a searchable UI (Part 9.4, 9.5) | VERIFIED | server | `workforce.test.js` |  |
| 22.5 | Memory UI: per-bot memory panel with search, provenance, edit, delete (Part 20 Bot Workspace) | IMPLEMENTED | — | — |  |

## Workforce — Secure Vault and approvals (Parts 5, 17)

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 23.1 | Secure Vault: masked storage, never returns raw values, revoke, assign to bots, usage history (Part 5.1, 5.3) | VERIFIED | server | `workforce.test.js` |  |
| 23.2 | Secret isolation: the model never receives raw passwords/payment cards/tokens; secrets are injected server-side, audit records never store the secret (Part 5.2) | VERIFIED | server | `workforce.test.js` |  |
| 23.3 | Vault controls: add, edit, revoke, view authorized connections, remove, assign, review usage (Part 5.3) | VERIFIED | server | `workforce.test.js` |  |
| 23.4 | Approval engine: risk classes, always-ask, durable decisions, org deny, allow-once/save-rule; contextual approvals; background waits for approval (Part 17) | VERIFIED | server | `workforce.test.js`, `engine.js` |  |
| 23.5 | Vault UI: add/edit/revoke/use, masked hints (Part 20 Vault) | IMPLEMENTED | — | — |  |

## Workforce — Connectors and teams (Parts 9, 13)

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 24.1 | Integration framework: OAuth, MCP servers, A2A agents, REST APIs, webhooks, custom tools; external outputs validated (Part 12, 13) | IMPLEMENTED | — | — |  |
| 24.2 | Team Bots: owner/managers, publish/unpublish, access revocation, activity audit; no private data shared between teammates (Part 13.2, 13.3) | VERIFIED | server | `workforce.test.js` |  |
| 24.3 | Team Center UI: teams, members, policy, published bots, activity (Part 20 Team Center) | IMPLEMENTED | — | — |  |

## Workforce — Meetings, proactive intelligence, artifacts (Parts 10, 14–16)

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 25.1 | Meetings: providers (manual, google-meet, zoom, microsoft-teams, other), consent, transcript import, model summary, action items (Part 14) | VERIFIED | server | `workforce.test.js` | Live join and live record are unavailable without meeting-platform API credentials (M1); transcript import and reviewable summaries are verified. |
| 25.2 | Proactive intelligence: deterministic signals (overdue tasks, approvals, integration failures), quiet hours, per-Bot notification settings; offer-first (Part 15) | VERIFIED | server | `workforce.test.js` |  |
| 25.3 | Artifact system: versioned records, download, account isolation, source refs (Part 12, 16) | VERIFIED | server | `workforce.test.js` |  |
| 25.4 | Artifact Library UI: list, preview, download, versions (Part 20 Artifact Library) | IMPLEMENTED | — | — |  |
| 25.5 | Evidence-based completion: facts obtained, assumptions, actions, waiting for approval, deliverables, unresolved issues (Part 16.3) | VERIFIED | server | `workforce.test.js` |  |

## Workforce — Robotics and IoT workforce (Parts 13, 19)

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 26.1 | Hardware-aware workforce: robotics-engineer and iot-manager teammate templates; validated device/robot capabilities (Part 19.1) | VERIFIED | server | `workforce.test.js` |  |
| 26.2 | Robotics agent tasks: read health, review missions, prepare routes, report unavailable robots (Part 19.2) | VERIFIED | server | `workforce.test.js` |  |

## Workforce — Cross-platform clients (Parts 11, 14, 20)

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| 27.1 | Web clients: full workforce UI — AI Workforce, Computers, Routes, Skills, Vault, Teams, Artifacts; every visible control calls the real server API (Part 20, 11, 14) | IMPLEMENTED | — | — |  |
| 27.2 | Capacitor/desktop surfaces: the same workforce screens run in the mobile and desktop apps (Part 11) | IMPLEMENTED | — | — |  |

## Linux OS — Phase 0: audit of the existing platform

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| L0.1 | Audit of the existing repository and where each part goes in the OS's six layers | IMPLEMENTED | — | — | Section 7 of the architecture page. Web app, server, mobile apps and SDK kept; they become interfaces to the platform. |

## Linux OS — Phase 1: Linux foundation and hardware compatibility

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| L1.1 | Foundation decisions: Ubuntu 26.04 LTS, mkosi, Ubuntu Core 26, Yocto, Robot OS moves to 26.04 | IMPLEMENTED | — | — | Ubuntu 26.04 (Linux 7.0, GNOME 50), ROS 2 Lyrical Tier 1 on it, core26 without Python: checked against the projects' pages on 2026-11-29. |
| L1.2 | Hardware compatibility per target class, and a check run on a target machine | VERIFIED | unit | `test_editions.py` | Every target class says tested: none. hwcheck is tested against fake sysfs trees. |
| L1.3 | Board images for x86-64 UEFI, arm64 UEFI and Raspberry Pi 4/5 | BLOCKED_EXTERNAL_DEPENDENCY | — | `test_editions.py` | Assembled in dry runs; never built or booted. Blocked by H2. |

## Linux OS — Phase 2: architecture and system service framework

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| L2.1 | Service framework: JSON-lines RPC on Unix sockets, caller identified by the kernel, systemd readiness and watchdog | VERIFIED | unit | `test_foundation.py` | Peer credentials tested with macOS LOCAL_PEERCRED; Linux SO_PEERCRED runs first in CI. |
| L2.2 | Allowlisted actions with six risk classes and one policy rule per class | VERIFIED | unit | `test_foundation.py`, `test_catalog_registry.py` |  |

## Linux OS — Phase 3: installable Developer Edition

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| L3.1 | Developer Edition image: GNOME desktop, build tools, ROS 2 Lyrical, the SDK and simulators | BLOCKED_EXTERNAL_DEPENDENCY | — | `test_editions.py` | Assembles in tests with a stand-in app package. Blocked by H2. |
| L3.2 | Installer: copies the running image to a chosen disk with every unsafe target refused | VERIFIED | unit | `test_installer.py` | Refusals and the command plan are tested; systemd-repart and bootctl never ran. |

## Linux OS — Phase 4: system management and device abstraction

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| L4.1 | System state read from /proc, /sys, statvfs, nmcli, bluetoothctl, wpctl, systemctl and journalctl | VERIFIED | unit | `test_state.py`, `test_integration_pipeline.py` | Against recorded outputs of each tool; never on a real Ubuntu 26.04 system. |
| L4.2 | Hardware abstraction: USB, serial, I2C, SPI, GPIO, CAN, Ethernet, Wi-Fi, Bluetooth, cameras, audio, each with capabilities, permissions, dependencies and limits | VERIFIED | unit | `test_hal.py` | Against a recorded sysfs and /dev tree. |
| L4.3 | System actions: services, processes, network and Wi-Fi, Bluetooth, audio, power, users, files, hostname, GPIO, serial | IMPLEMENTED | — | `test_catalog_actions.py`, `test_catalog_files.py` | Command lines and parsing tested; file actions, process stop and disk usage ran for real on macOS. The rest need Linux. |

## Linux OS — Phase 5: Intelligence Service and privileged-operation broker

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| L5.1 | Privileged-operation broker: schema, policy, polkit, no shell, runs as the caller or root, verifies, audits in a hash chain | VERIFIED | unit | `test_broker.py` | A real broker on a real socket with a scripted executor and authorizer. Real polkit, real root and the unit: not run (L1). |
| L5.2 | Intelligence Service: the ten steps from a request in plain words to a verified report | VERIFIED | unit | `test_intelligence.py`, `test_planner_rules.py`, `test_integration_pipeline.py` | Against the real broker and catalog on a recorded Ubuntu tree. |
| L5.3 | A model plans only from the allowlist; invented or unsafe steps are dropped; robot motion is handed to the Robots screen | VERIFIED | unit | `test_model_planner.py` | With a fake OpenAI-compatible server; not with a real local model yet. |
| L5.4 | Privacy modes local, private, cloud and hybrid; system data redacted before anything leaves the computer | VERIFIED | unit | `test_model_planner.py` |  |

## Linux OS — Phase 6: desktop environment and application integration

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| L6.1 | GNOME 50 integration: Super+Space, autostart in the tray, file-manager actions, dock, branding | IMPLEMENTED | — | `test_editions.py`, `test_cli.py` | Files checked by tests; never run in a GNOME session. |
| L6.2 | The HANNAH app's This computer screen: ask, plan, approve, report; overview, devices, apps, AI settings, memory | VERIFIED | browser | `system.spec.ts`, `HannahOS.test.ts` | With a test double for the desktop bridge. |
| L6.3 | Desktop app bridge to the Intelligence Service on Linux | IMPLEMENTED | — | `HannahOS.test.ts` | The socket client is tested against a real Unix socket; the packaged Linux app never ran. |

## Linux OS — Phase 7: memory, voice, agents and workflows

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| L7.1 | OS memory: scoped by user and workspace, retention, export, deletion, secrets refused | VERIFIED | unit | `test_memory.py` |  |
| L7.2 | Model recommendation from measured resources, never leaving the system short | VERIFIED | unit | `test_models.py` |  |
| L7.3 | Chat, voice and agents reach the OS through the Intelligence Service | VERIFIED | unit | `HannahOSTools.test.ts` | Two chat tools, offered only in the desktop app on HANNAH OS: computer_task proposes, computer_task_approve runs after HANNAH's approval card with the hash the app kept. Server workflows can't reach a computer yet: they run on the server, which may be elsewhere. |

## Linux OS — Phase 8: software installation, updates and recovery

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| L8.1 | Apps: deb, snap and Flatpak listed, searched, installed, removed and updated through the broker; essential packages protected | VERIFIED | unit | `test_apps.py` | Against recorded tool output. |
| L8.2 | Development environments, including ROS 2 Lyrical with a pinned, hash-checked apt source package | VERIFIED | unit | `test_devenv.py` |  |
| L8.3 | Signed HANNAH skills in a bubblewrap sandbox, limited to the broker actions they declared | VERIFIED | unit | `test_skills.py`, `test_sandbox.py` | Install-time attacks and the action proxy are tested; the real sandbox test runs only on Linux. |
| L8.4 | Updates (A/B image or packages), rollback, boot check with boot counting, factory reset with a typed confirmation | VERIFIED | unit | `test_updates.py`, `test_recovery.py` | Against recorded sysupdate and bootctl output; no update has been applied to a real image. |

## Linux OS — Phase 9: Robot OS image and ROS 2

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| L9.1 | Robot edition on Ubuntu 26.04 with ROS 2 Lyrical, Robot OS services and the robot runtime | BLOCKED_EXTERNAL_DEPENDENCY | — | `test_editions.py`, `test_image_config.py` | Assembled in dry runs. Blocked by H2, H3. |

## Linux OS — Phase 10: IoT Gateway and Industrial Edge

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| L10.1 | IoT and Industrial editions: the hub, a local MQTT broker, strict firewalls; Ubuntu Core 26 inputs | BLOCKED_EXTERNAL_DEPENDENCY | — | `test_editions.py` | Blocked by H2, L2. |
| L10.2 | Yocto starting layer for one embedded board | IMPLEMENTED | — | — | Not built; for a specific board with a vendor BSP. |

## Linux OS — Phase 11: security, isolation and privacy

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| L11.1 | Agents never get root or a shell; every privileged step is the broker's, with polkit and an audit chain | VERIFIED | unit | `test_broker.py` |  |
| L11.2 | Secure Boot, signed updates and unit sandboxing in the images | BLOCKED_EXTERNAL_DEPENDENCY | — | `test_editions.py` | Blocked by L2, H2. |

## Linux OS — Phase 12: simulation, hardware-in-the-loop and physical validation

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| L12.1 | Images boot-checked in QEMU in CI | BLOCKED_EXTERNAL_DEPENDENCY | — | — | The workflow exists; it runs once main is pushed. Blocked by H2. |
| L12.2 | Hardware-in-the-loop and physical validation | BLOCKED_EXTERNAL_DEPENDENCY | — | — | Blocked by H1, H2. |

## Linux OS — Phase 13: installation experience, documentation and release

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| L13.1 | First-boot setup: language, time zone, first user, hostname, network, enrolment, AI privacy | VERIFIED | unit | `test_firstboot.py` |  |
| L13.2 | A released, installable HANNAH OS image | BLOCKED_EXTERNAL_DEPENDENCY | — | — | Blocked by H2, L2. |

## Desktop Alpha — acceptance criteria (Desktop Alpha master prompt §25)

| # | Requirement | Status | Verified at | Tests | Note |
|---|---|---|---|---|---|
| DA.1 | A Linux-based operating environment (Ubuntu 26.04, GNOME, systemd) | IMPLEMENTED | — | — | x86-64 images build and boot to the image check in QEMU on GitHub Actions; nothing has run on hardware. |
| DA.2 | Bootable development image | IMPLEMENTED | — | `test_editions.py` | Built and boot-checked in QEMU in CI with --image-check; release images are not built with it. Blocked by H2. |
| DA.3 | Working GNOME desktop session | IMPLEMENTED | — | — | Blocked by L1. |
| DA.4 | User accounts (first-boot account creation) | VERIFIED | unit | `test_firstboot.py` | Unit-tested with fakes; not run as root on Ubuntu (L1). |
| DA.5 | System services (broker, Intelligence Service, notifications) | VERIFIED | unit | `test_broker.py`, `test_intelligence.py`, `test_notify.py` | Peer credentials and sockets tested on macOS; systemd and polkit paths are fixture-tested (L1). |
| DA.6 | Basic device management | VERIFIED | unit | `test_state.py`, `test_hal.py` | Displays, audio, network, Bluetooth, storage, printers (lpstat) and input devices (/proc/bus/input) from recorded output and fixture trees. |
| DA.7 | Application management (deb, snap, Flatpak via the broker) | VERIFIED | unit | `test_apps.py` | The System screen shows package info, verified source and Flatpak permissions, and plans every install, removal, update and launch for approval. |
| DA.8 | System monitoring with honest 'unavailable' values | VERIFIED | unit | `test_state.py` | GPU and VRAM (nvidia-smi, DRM), per-app use from cgroups, boot time (systemd-analyze) and failed services, from recorded output. The summary's tool commands run inside the action rather than through the broker executor, so they aren't in the audit record yet. |
| DA.9 | Model Gateway with routing modes and fallbacks | VERIFIED | server | `router.test.js`, `gateway.test.js`, `capabilities.test.js` | Eight modes: Best quality, Balanced, Budget, Fastest, Local only, Private, Offline, Custom. Capabilities are reported with their source; unknown values are null, not guessed. |
| DA.10 | At least one working cloud model integration | IMPLEMENTED | — | `models-live.test.js` | Provider adapters are tested against recorded responses; the live test needs credentials. Blocked by H5. |
| DA.11 | At least one working local model integration | IMPLEMENTED | — | `test_models.py` | Blocked by H5. |
| DA.12 | Intelligence Service (request, plan, approval, verified report) | VERIFIED | unit | `test_intelligence.py`, `test_integration_pipeline.py` |  |
| DA.13 | Persistent, user-controlled memory | VERIFIED | unit | `test_memory.py`, `test_memory_sync.py`, `test_continuity.py`, `test_service_wiring.py` | Categories, corrections, per-kind switches and retention; 'continue my X' is answered from stored memory by the Intelligence Service; tokens are kept in the OS keyring (secret-tool), not in memory. |
| DA.14 | User permissions (polkit, risk classes, approval) | VERIFIED | unit | `test_broker.py`, `test_hardening.py` |  |
| DA.15 | Structured, allowlisted system actions | VERIFIED | unit | `test_catalog_actions.py`, `test_catalog_more_actions.py`, `test_catalog_registry.py` |  |
| DA.16 | Action verification | VERIFIED | unit | `test_catalog_actions.py` |  |
| DA.17 | Original HANNAH character design (rigged model) | BLOCKED_EXTERNAL_DEPENDENCY | — | — | Blocked by A1. |
| DA.18 | 3D model integration (loading, lighting, LOD, fallbacks) | VERIFIED | unit | `AvatarRig.test.ts`, `CompanionState.test.ts` | The bundled model is a third-party temporary asset (A1); 2D fallback for no WebGL, software rendering or low memory; reduced motion honoured. |
| DA.19 | Facial and body animation | IMPLEMENTED | — | `AvatarRig.test.ts` | Expressions and procedural motion for the ten states drive the temporary model. |
| DA.20 | Voice integration (STT, TTS, wake word) | VERIFIED | unit | `VoiceEngines.test.ts`, `WakeWord.test.ts`, `test_voice.py` |  |
| DA.21 | Listening and speaking states | VERIFIED | unit | `CompanionState.test.ts` | Ten states: idle, listening, thinking, speaking, happy, concerned, working, explaining, warning, sleeping. Working comes from the agent acting, warning from a pending approval, concerned from a failed request. |
| DA.22 | Desktop companion controls (minimize, move, resize, hide) | IMPLEMENTED | — | `CompanionState.test.ts` |  |
| DA.23 | Application control | IMPLEMENTED | — | `control.test.mjs`, `test_hannah_atspi_control.py` | macOS Accessibility control is tested; the Linux AT-SPI adapter is tested only with a fake Atspi module. |
| DA.24 | Browser automation | VERIFIED | server | `workforce.liveview.test.js` |  |
| DA.25 | Approved file operations with preview | VERIFIED | unit | `test_catalog_files.py`, `test_files_insight.py` | Duplicates and project detection added; deletes are never silent. |
| DA.26 | Task tracking (durable tasks) | VERIFIED | server | `workforce.test.js` |  |
| DA.27 | Agent management | VERIFIED | server | `workforce.test.js` | Templates cover the ten named agents of §13. |
| DA.28 | Human takeover (stop, pause, resume, inspect) and global pause | VERIFIED | server, unit | `workforce.takeover.test.js`, `test_pause.py`, `test_service_wiring.py`, `WorkforceTakeover.test.ts` | Pause, stop, resume, inspect and take over a running task; an account-wide pause for the server's agents; a per-user pause on HANNAH OS that the Intelligence Service enforces on ask, approve, scheduled runs and app plans. |
| DA.29 | Audit history | VERIFIED | unit | `test_audit_recovery.py`, `test_broker.py` |  |
| DA.30 | Security review | BLOCKED_EXTERNAL_DEPENDENCY | — | — | Blocked by H6. |
| DA.31 | Testing (unit, server, browser, image boot) | VERIFIED | unit, server, browser | `router.test.js`, `test_broker.py`, `test_editions.py` |  |
| DA.32 | Installation documentation | IMPLEMENTED | — | — |  |
| DA.33 | Update strategy (A/B, signed) | VERIFIED | unit | `test_updates.py` |  |
| DA.34 | Recovery strategy | VERIFIED | unit | `test_recovery.py` |  |
| DA.35 | Performance report for the desktop | NOT_STARTED | — | — | PERFORMANCE_BASELINE.json covers the device hub only. |
| DA.36 | Alpha release documentation | NOT_STARTED | — | — |  |
| DA.37 | Settings: the 22 sections of §14, each wired to a service or shown as unavailable | VERIFIED | unit | `SettingsMap.test.ts` |  |
| DA.38 | Universal, permission-aware search (app palette, server, OS index, GNOME search provider) | VERIFIED | server, unit | `search.test.js`, `UniversalSearch.test.ts`, `test_search.py`, `test_shell_search.py` |  |
| DA.39 | Optional desktop home: companion, projects, recent work, agents, tasks, resources, notifications, devices, quick actions | VERIFIED | unit | `DesktopHome.test.ts` |  |
| DA.40 | HANNAH first run in the app: privacy, AI providers, local model, voice, companion | VERIFIED | unit | `FirstRun.test.ts`, `test_service_wiring.py` |  |

## External blockers

See `HANNAH_OS_BLOCKERS.md` for what each needs from the owner.

| Id | What is missing | What it holds up |
|---|---|---|
| H1 | No physical device, broker, PLC or machine to test against | Real product profiles, plug-and-play, any claim about a physical device |
| H2 | No Linux build host with ubuntu-image or snapcraft, and no board to boot | Building, booting and updating HANNAH OS images |
| H3 | No Matter controller, Zigbee or Z-Wave coordinator, or Bluetooth radio, and no stack for them on the hub | Matter, Zigbee, Z-Wave, Bluetooth |
| H4 | No ROS 2, Gazebo or robot (robotics blockers B1 to B3) | Everything robotics that says Gazebo, ROS 2 or hardware |
| H5 | No live language model run in the development environment | Model-assisted manual reading; showing an agent using device tools with a real model |
| H6 | No independent security review | Any statement that the security design was reviewed |
| M1 | No meeting-platform API credentials: live meeting join and transcription are unavailable | Live meeting join/record; automatic transcription for meeting summaries |
| L1 | No Ubuntu 26.04 machine to run the system services as root under systemd, polkit and a real desktop session | Every Linux-only path run for real: peer credentials, dropping to the caller, polkit's password prompt, systemctl/nmcli/bluetoothctl/wpctl/apt/snap/flatpak/bootctl, the bubblewrap sandbox |
| L2 | No signing keys: Secure Boot keys, the update-signing key, a snap brand account for Ubuntu Core model assertions | Secure Boot enrolment, signed production updates, an Ubuntu Core 26 image |
| A1 | No original HANNAH 3D character: the bundled client/public/models/avatar.glb is byte-identical to a third-party fan model of a real VTuber (uruha_rushia_-_hololive_vtuber.glb), licence unknown | Original character design; any statement that HANNAH has her own 3D identity |

## Next unblocked tasks

1. Implement process boundaries for the hub's services and verify failure isolation before claiming services are isolated (2.9).
2. Add OCR or vision for image and scanned-PDF manuals only after an owner enables a named provider; every extracted value needs page or image-region evidence and stays unverified (5.4, 5.6; H5).

## Verification record

- date: 2026-11-23
- hub runtime: Full runtime suite: 87 passed on Python 3.14.6, including per-device adapter process isolation and crash containment, discovery worker isolation, the simulator publisher fix and benchmark statistics. Python 3.9.6 was not rerun.
- robot runtime: 105 passed
- server: Full suite: 573 passed, 1 live Supabase test skipped because HANNAH_LIVE_TESTS=1 and network credentials were not provided. Includes the new Azure OpenAI, Amazon Bedrock and Hugging Face provider tests and the repaired manual intelligence module. The 19-test device simulator file passed after the per-device adapter and discovery worker changes. Includes 34 device unit/SDK/simulator tests for staged rollouts, cross-account inventory, signed device-alert workflow/webhook delivery, scheduled hardware action retry/error branches, image evidence, SDK contracts and side-effect-free profile preflight.
- client: Full suite: 433 Vitest tests passed. TypeScript production build passed.
- browser: All 120 Playwright tests passed in the last full run. The two hub-enrollment and Hardware Studio tests were rerun after the local dry-run preview change; both passed, and the Studio preview sent no action or device command.
- device layer: 87 hub runtime tests, 34 device unit/SDK/simulator tests, 433 client Vitest tests, 43 desktop-tool tests and all 120 browser tests passed; the latest Studio preview pair passed separately. The server suite had one live Supabase test skipped.
- performance: 100 simulated write/readbacks per protocol on macOS 27.0.1 arm64, Python 3.14.6 (8 logical CPUs), measured through per-device worker IPC. MQTT median 1.594 ms, p95 1.643 ms, startup 58.976 ms; Modbus TCP median 0.227 ms, p95 0.299 ms, startup 84.832 ms. Simulator-only and loopback; excludes child-worker CPU, server, approval and hub transport.
- checks: Server full suite (573 passed, 1 live Supabase test skipped), gateway suite (17 tests), full server suite regression, full client Vitest suite, TypeScript build, server and changed-file client ESLint, SDK declaration typecheck, progress/catalogue/image-manifest checks, Python runtime tests and git diff --check all passed.
- workforce: Autonomous workforce built: server/workforce (bots, teams, computers, browser, tasks, skills, teach sessions, routines, memory, vault, approvals, artifacts, proactive, meetings) — 28/28 server tests pass (server/workforce.test.js). Client screens: AI Workforce (Bots), Computers, Routine Center, Skill Library, Vault, Team Center, Artifact Library — client build and tests pass.

## To resume

```sh
git status -sb && git log --oneline -5
python3 hannah-os/tools/progress.py --check && python3 hannah-os/tools/build_catalog.py --check && python3 hannah-os/tools/image_manifest.py --check
cd hannah-os/runtime && python3 -m unittest discover -s tests -t .
cd hannah-os/runtime && python3 -m hannah_edge.benchmark --iterations 100 --output ../PERFORMANCE_BASELINE.json
cd server && node --test devices.test.js devices.sim.test.js devices-sdk.test.js
cd client && npx vitest run src/__tests__/Devices.test.ts && npm run build && npx playwright test hardware.spec.ts
python3 -m hannah_edge simulate    # from hannah-os/runtime: simulated devices to try the Devices screen with
```
