# HANNAH OS — security architecture

How HANNAH keeps a model, a stranger, a faulty device or a bad document from changing something in the physical world, and, on the HANNAH OS desktop, from changing the computer itself (section "Desktop Alpha: actions on the computer", at the end). It has **not been reviewed by anyone independent** (blocker H6). HANNAH is not safety-certified and is not a safety system.

## Who trusts whom

| Boundary | What crosses it | How it is protected |
|---|---|---|
| Person → server | Sign-in, approvals, device settings | The account's session. Adding, changing or removing a hub or a device, switching a device on and choosing what may be changed need a signed-in person; a developer key can't do them |
| Model → Action Engine | A tool call: a device name, a point id, a value | The permission level, the Device Safety Gateway, and approval. A model has no other road to a device |
| Server → hub | Configuration and commands | Each is signed with a key derived from the hub's secret. A command names the hub, has a sequence number that only goes up, and expires in 20 seconds |
| Hub → server | Reports and results | Each request is signed over hub id, time, a counter that must increase, method, path and the body's hash |
| Hub → device | The device's own protocol | Whatever the protocol has: TLS and a password for MQTT when the broker offers them; nothing for Modbus |
| Device → hub | Readings | Data only. A value that isn't the point's type, or is far outside its range, is dropped and counted |
| Document → server | A manual | Data only. See "Untrusted input" |

## A hub's identity

1. A signed-in person creates the hub and gets a one-time code (8 characters, 15 minutes, stored as a hash).
2. The hub sends the code. The server answers once with a 256-bit secret and stores it sealed in the key vault (`server/vault.js`). The code can't be used again.
3. Both sides show a fingerprint of the key, so a person can check which computer enrolled.
4. Three keys are derived from the secret: one signs the hub's requests, one verifies commands, one verifies the configuration.
5. On the hub the key file is readable only by its user (mode 600); `doctor` fails if it isn't.
6. Revoking a hub deletes its key on the server: its next request is refused. Rules already on it keep running until it is switched off, and the screen says so.

The trade-off: with HMAC the server holds each hub's key, so a server compromise can command hubs within what each device's allow-list permits. Public-key signatures would remove that; they need a cryptography library on the hub, which the hub avoids today.

## What the hub holds by itself

Whatever the server sends, the hub (`hannah-os/runtime/hannah_edge/hub.py`):

- ignores a configuration or command whose signature is wrong, that names another hub, or (for configuration) is older than the one it has;
- runs a command once, in order, before it expires; the last sequence number is kept on disk, so a restart doesn't reopen the window;
- writes only to a point on that device's allow-list, with a value of the point's type inside its range, at most once a second per point;
- does not obey a configuration file that was edited on disk: the saved copy is verified like a fresh one;
- has no method that takes a topic, a register or a URL from a command.

## The Device Safety Gateway

`server/devices/safety.js`. A change is refused, with the reason and before anyone is asked to approve it, when the device isn't switched on, its hub is away, the device isn't reporting, the point doesn't exist or is read-only, a person hasn't allowed it, or the value doesn't fit. It then decides who is asked: an elevated or high-risk point asks every time, whatever the permission level. When a hub is away **nothing is queued**: a change never happens later.

## Untrusted input

| Input | Rule |
|---|---|
| A model's output | A tool call with a device name, a point id and a value. Checked like any other request |
| A manual | Read as text. A value is shown only with the page and the line it came from, and only if that line is in the document and contains the value. Whatever a manual says, the proposal has no writable point and one fixed permission; it is "experimental"; a person still has to check it, and the hub still has to reach the device |
| Voltage, current, wiring | Reported for a qualified person to check against the device's rating plate. Never used |
| A device's messages | Typed and range-checked on the hub, typed again on the server |
| A profile | Validated field by field. It can't expose firmware, resets, passwords or pairing; can't write to a number without a range; can't use a wildcard topic; can't put a secret into a topic |
| Settings a person enters | Checked against the profile. A value that goes into a topic or a path may contain only letters, digits and `. _ - : /` |
| A published profile | Ed25519 signature against keys the person trusts; a revoked key is refused; the review lists what it can change and at what risk |
| An update bundle | Must match the announced size and SHA-256, unpack to ordinary files inside its own folder, be the version it says, and pass a health check; then it is on probation with a way back |

## Network

- A hub listens on no port. The first-boot configuration denies all incoming connections.
- The hub talks to HANNAH over HTTPS. Plain HTTP is accepted only to the same computer, or with an explicit flag on a closed development network.
- MQTT and HTTP without encryption are accepted only to an address on the local network. Modbus TCP is accepted only to an address on the local network, with no flag to allow another.
- A hub does not scan a network. It looks at one broker's topics, or lists serial ports, when a signed-in person asks.

## Privacy

- Readings are kept for 24 hours (a value is stored when it changes, and at least once a minute); events for 30 days.
- A device's passwords are sealed in the vault and are sent only to that device's hub, inside the signed configuration, over TLS.
- A manual is read on the server and not stored. Only the values found, with their quotes, are kept beside a profile the person chose to keep.
- No reading, manual or device detail is sent to a model provider by the device layer. A model sees device data only when a person asks it something and a tool returns the answer. No model is called to read a manual.
- There is no camera support for devices. Robot cameras have their own rules (`docs/robotics/SENSORS_AND_PERCEPTION.md`).

## Not done

- An independent review.
- Secure boot, signed images and disk encryption: they belong to an image that hasn't been built.
- Per-device built-in adapters and read-only discovery have process boundaries, but run as the same user with the same permissions and are not sandboxes. Automation, telemetry and updates remain in the main process, and no worker has its own systemd unit. Nothing third-party runs on a hub today.
- Per-publisher key management in the app.
- Key rotation for a hub other than enrolling it again with a new code.
- Rate limits per account on device changes beyond the Action Engine's and the hub's one write a second per point.

## Desktop Alpha: actions on the computer

On the HANNAH OS desktop the thing an agent might change is the computer: its packages, services, network, files and users. The design is ADR [0007](adr/0007-privileged-operation-broker.md) (the broker), [0006](adr/0006-desktop-shell.md) (GNOME's polkit agent) and [0008](adr/0008-application-packaging.md) (sandboxed skills). The service map and the transports are in [HANNAH_OS_MASTER_ARCHITECTURE.md](./HANNAH_OS_MASTER_ARCHITECTURE.md) §8.

Status words below are the same as there: **built** (merged, tests pass, Linux-only parts tested with fakes and **never run as root on a real Ubuntu 26.04 system**, blocker L1), **planned** (a Desktop Alpha package is building it and it is not merged), **not started**. Nothing here has been validated on a real machine, and the polkit password dialog has never been shown by this code in a real GNOME session.

### Four kinds of actor

| Actor | Who it is | How it is identified | What it may do | Where it is enforced |
|---|---|---|---|---|
| **User** | The signed-in person at the desktop, or in the app | On the OS, the kernel's uid for the socket caller (SO_PEERCRED); on the server, the account session | Read their own system state; approve or reject a plan; confirm user-level changes; stop HANNAH | `hannah_os/rpc.py`, `intelligence/server.py` (refuses any uid but the owner), server `accountAuth` |
| **Agent** | A model plan in the Intelligence Service, a workforce bot, a routine, a skill | It has no identity of its own on the OS: it acts through the Intelligence Service, which runs as the user; on the server, a bot id inside the user's account, or a developer key (`hk_`) | Propose plans made only of catalog actions; run read actions; run anything else only after a person's approval. **Never approves anything**: a page, an email, a tool result or a model reply is never an approval | Broker `confirmed` + polkit; `intelligence.approve` needs the plan's id and hash from the app; `server/actions/permissions.js` (only a session approves, changes levels or resumes); `server/workforce/approvals.js` |
| **Admin** | A local account in the `sudo` or `hannah-admin` group (the first account made at setup is one) | Group membership read from the system's user database by the broker (`broker.ADMIN_GROUPS`); polkit's `auth_admin` | Authorize privileged, hardware and destructive actions with their password; read every user's audit records | `policy.py`, `platform/data/polkit/org.hannah.os.policy`, `broker.audit` |
| **System** | systemd units that run without a person: `hannah-broker`, `hannah-boot-check`, `hannah-image-check`, `hannah-flathub`, `hannah-firstboot` (headless editions), systemd-sysupdate | The unit's own account (root or a dedicated user), started by systemd, not by a request | Only what the unit's fixed program does; no model is inside any of them | The unit files in `platform/data/systemd` and `images/mkosi/**/systemd`, with systemd sandboxing |

Consequences to keep in mind:

- On the OS the broker sees the **user's** uid for a request an agent proposed, because the Intelligence Service runs as the user. The difference between "the user did it" and "an agent did it" is therefore not the uid but the path: an agent's step reaches the broker only through `intelligence.approve`, which runs the steps the person approved for that exact plan hash, and its audit record carries the `plan_hash`. A privileged step still needs polkit, which asks the person for an administrator's password in their own session.
- On a single-person desktop the user is usually also the admin. "Admin approval" then means the person types their own password into GNOME's polkit dialog; it is still a separate, OS-owned confirmation that no HANNAH process can answer.
- The Intelligence Service's user unit sets `NoNewPrivileges=yes` (`platform/data/systemd-user/hannah-intelligence.service`), so nothing it starts can gain privileges through `sudo` or a setuid binary. Written, not run under a real systemd user manager (L1).
- Scheduled requests (systemd user timers) run as the user and only re-run plans whose steps need nothing beyond the reads and user changes approved when they were scheduled (`intelligence.run_scheduled`).

### Risk classes

The spec's four categories map onto the broker's risk classes (`hannah_os/actions.py`, `policy.py`). At this commit the catalog has 83 actions: 27 read, 21 user, 24 privileged, 6 hardware, 3 destructive, 2 safety-critical (counted from `hannah_os.actions.REGISTRY`).

| Spec category | Broker class | Who decides | polkit action and default | Examples |
|---|---|---|---|---|
| read-only | `read` | Allowed for every local user, no prompt | none | `service.status`, `service.failed`, `updates.check`, `recovery.status` |
| user | `user` | The person confirms; runs as the caller, never as root | none | `files.move`, `files.organize`, `timers.create`, `skills.install`, `process.stop` (own processes) |
| privileged | `privileged` | The person confirms, then polkit | `org.hannah.os.privileged`, `auth_admin_keep` (the admin password, remembered briefly) | `apps.install`, `service.restart`, `wifi.connect`, `users.create`, `updates.apply`, `recovery.rollback` |
| privileged (hardware) | `hardware` | The person confirms, then polkit | `org.hannah.os.hardware`, `auth_admin_keep` | `gpio.set`, `serial.write`, `bluetooth.pair`, `display.brightness` |
| destructive | `destructive` | The person confirms, then polkit, **every time** | `org.hannah.os.destructive`, `auth_admin` (never remembered) | `users.delete`, `containers.remove`, `recovery.factory_reset` (also needs the typed phrase) |
| (outside the four) | `safety-critical` | **Refused** by the broker; `runs_as="never"` is enforced when the action is registered | none | `robot.move`, `robot.mission.start`: described for the planner only; motion goes through the robot's own safety chain |

Erasing a disk is not a broker action at all: only the installer does it, run by a person as root in the live session, with the disk path typed twice (deployment guide §1.2).

The server keeps its own, compatible scales for actions that never touch the OS: the workforce's `low / medium / high / critical` (critical is refused by the workforce API; high always asks, even at "autonomous") and the Action Engine's per-service levels 1–5. They decide what a bot may *ask* for; on the OS the broker decides again by itself.

### Revocable agent permissions

| Permission | How a person takes it back | Status |
|---|---|---|
| A standing permission ("grant") for an agent to act without asking | `DELETE /api/account/permissions/grants/:id`; lowering a service's level below 4 revokes its grants automatically | built (`server/actions/permissions.js`) |
| A service's autonomy level | `PUT /api/account/permissions` (session only) | built |
| A bot's autonomy and status | Set the bot to Observe or Suggest, or to `paused` | built (`server/workforce/bots.js`, `approvals.js`) |
| A bot's use of a vault secret | Revoke the vault entry; its next use fails | built (`server/workforce/secrets.js`) |
| An agent's or workflow's use of an OS skill | `skills.unassign`, `skills.remove`; unattended changes are a separate opt-in (`skills.allow_unattended`) | built (`hannah_os/catalog/skills.py`) |
| A scheduled OS request | `timers.remove` | built (`hannah_os/catalog/timers.py`) |
| Approval of a single OS plan | Nothing to revoke: approval is per plan and per hash; a changed plan has a different hash and needs a new approval. `intelligence.cancel` drops one that wasn't approved | built |
| Privileged OS actions | There is no standing grant at all: each needs polkit (and the remembered password expires) | built |
| One place to see and revoke every OS-side agent permission | — | **planned (P07 with P04's settings map)** |

### Global pause and stop

| Where | What it does | Status |
|---|---|---|
| Server, Action Engine: `POST /api/actions/stop` | Cancels what was waiting and refuses everything but reading until a signed-in person resumes (`POST /api/actions/resume`; a developer key can't) | built (`server/actions/permissions.js`, tested in `server/operator.test.js`) |
| Desktop control: Ctrl+Alt+Shift+Escape | Stops the app's control of the screen, even when its window is hidden | built (`client/electron-main.ts`); not run on Linux |
| Workforce: pause, resume, take over every running task and routine; one global pause that the workforce runner honours | — | **planned (P03)**. Today the runner does not consult the Action Engine's stop; tasks can be cancelled one at a time |
| OS: an Intelligence Service pause that refuses new plans and approvals until the person resumes | — | **planned (P07)** |
| Robots and machines | HANNAH's stop is a software request; an emergency stop is hardware on the machine | by design |

### Secrets

- **Server**: account and workforce secrets are sealed in the vault (`server/vault.js`, `server/workforce/secrets.js`). Approval payloads carry a vault id and a hint, never the value.
- **OS memory refuses credentials** (`memory.py` raises `SecretRejected`), and notifications cut anything that looks like one before it can show on a lock screen (`notify.py`).
- **Skills can't see the keyring**: the bubblewrap sandbox hides `~/.local/share/keyrings`, `~/.ssh`, `~/.gnupg`, HANNAH's own files (`~/.config/hannah`, `~/.local/share/hannah` with the memory database and the sync passphrase, `~/.local/state/hannah`) and browser profiles (`hannah_os/skills/sandbox.py`).
- **OS keyring vault: planned (P07).** Today the Intelligence Service reads endpoint tokens for its private and cloud modes from `/etc/hannah/os.json` and `~/.config/hannah/os.json` (`intelligence/config.py`), which are plain JSON protected only by file permissions. P07 moves them into the user's Secret Service keyring (gnome-keyring is in the desktop image). Until it merges, a token in that file is readable by anything running as the user.

### The AI never gets root or a shell

- No action in the catalog takes a command line. An action's `build` turns validated parameters into argument vectors, run with `shell=False`, with a timeout, an environment of the broker's choosing and, for `user` actions, the caller's uid and gid (`hannah_os/actions.py`, `broker.py`).
- Parameters are checked against each action's schema and semantic checks before anything runs; unknown request keys are refused; secret parameters are redacted in the audit log.
- Each run is followed by reading the system back when the action defines it; "done" means verified, else the answer is `not-verified`.
- Every request, allowed or denied, is appended to a hash-chained audit log; `broker.audit_verify` checks the chain.
- The broker's unit is sandboxed by systemd (`ProtectSystem=`, `ProtectKernelTunables=`, and more in `platform/data/systemd/hannah-broker.service`).
- The workforce's cloud computers are not the user's desktop: their terminal runs allow-listed programs without a shell, each narrowed by a sandbox driver (bubblewrap on Linux, sandbox-exec on macOS), with outbound traffic through an egress proxy (`server/workforce/sandbox.js`, `egress-proxy.js`).

### Voice is just another way to type

- On the OS, `intelligence.transcribe` turns audio into text on the computer (whisper.cpp); the text goes through `intelligence.ask` like typed text, gets the same plan, risk classes and approval. A transcript can't approve a plan: approval is `intelligence.approve` with the plan's id and hash, sent by the app's control. Built.
- The wake word runs on the device; no audio goes to the cloud for it. Built (`client/src/services/WakeWord.ts`).
- In the app, tests that a spoken "yes" can never become an approval or a permission change, and the same authorization path for every voice engine: **planned (P13)**.

### The frontend holds no secrets and no privilege

- The app's page has no Node and no socket. It reaches HANNAH OS only through a preload that exposes two functions; the main process accepts calls only from HANNAH's own top frame, only for `api.INTELLIGENCE_METHODS`, and only with parameters that pass validation (`client/electron-hannah-os.ts`, `client/src/services/hannahOSProtocol.ts`).
- Provider keys, vault entries and tokens live on the server or, on the OS, in configuration outside the page (keyring planned, above). The website's "remember my key" keeps a visitor's own key in an HttpOnly, SameSite=Strict cookie that page scripts can't read (`server/remembered-key.js`).
- Nothing in the page runs as root, and an OS screen off HANNAH OS shows "unavailable" (`client/src/services/HannahOS.ts`).

### Not done for the Desktop Alpha

- An independent review (H6).
- Any run of the broker, polkit or the Intelligence Service under systemd on Ubuntu 26.04 (L1).
- Secure Boot keys and the update-signing key (L2); see [HANNAH_OS_DEPLOYMENT_GUIDE.md](./HANNAH_OS_DEPLOYMENT_GUIDE.md) §1.
- Disk encryption for the desktop image.
- The OS keyring vault and OS-side pause (P07), the workforce global pause (P03), voice authorization tests (P13): planned.
