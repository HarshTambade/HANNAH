# HANNAH OS: how the existing components fit the operating system

HANNAH OS is the installable Linux system described in
[`hannah-os/HANNAH_OS_MASTER_ARCHITECTURE.md`](../../hannah-os/HANNAH_OS_MASTER_ARCHITECTURE.md)
§7. This page says where each part of HANNAH that existed before it runs, how
it reaches the OS, who owns its data, and how it moves over. Nothing is
discarded: every component keeps working on its own, and the OS adds a local
path next to it.

No HANNAH OS image has been built or booted, and nothing here has been tested
on hardware. "Planned" means no code exists for it yet.

## The two local OS services everything else meets

| Service | Runs as | Socket | Code |
|---|---|---|---|
| Privileged-operation broker | system service, root (`hannah-broker.service`) | `/run/hannah/broker.sock` (0660, group `hannah`); caller identified by SO_PEERCRED | `hannah-os/platform/hannah_os/broker.py` (ADR 0007) |
| Intelligence Service | user service, one per signed-in user (`systemctl --user`, `hannah-intelligence.service`) | `$XDG_RUNTIME_DIR/hannah/intelligence.sock` (0600) | `hannah-os/platform/hannah_os/intelligence/` |

The Intelligence Service turns a request in plain words into a plan of
allowlisted actions, inspects the system through the broker's read actions,
gets approval and sends approved steps to the broker as that user. The broker
re-validates each step, asks polkit when the risk class needs it, runs it,
reads the result back and appends to a hash-chained audit log under
`/var/lib/hannah`. Robot and machine motion is `safety-critical` and never
run by the broker (`hannah_os/catalog/robot.py`, `runs_as="never"`).

The platform package, both units, the polkit policy and the sysusers/tmpfiles
files are put into every edition by `hannah-os/images/tools/assemble.py`
(`PLATFORM_FILES`, `PLATFORM_DIRS`).

## Privacy modes of the Intelligence Service

From `hannah-os/platform/hannah_os/intelligence/config.py`
(`/etc/hannah/os.json`, then `~/.config/hannah/os.json`):

| Mode | Where the model runs | What leaves the computer |
|---|---|---|
| `local` (default) | A model on this computer: a loopback HTTP endpoint (Ollama, llama.cpp server, LM Studio; found by `hannah_os/models.py`) or a unix socket | Nothing |
| `private` | A HANNAH server the user runs, via its `/v1/chat/completions` as `hannah-auto` with routing mode `private` | The request to that server; `server/router.js` never sends a `private` request to a hosted provider |
| `cloud` | A remote HANNAH or provider | The redacted request and the action catalog only; never inspection results or memories |
| `hybrid` | Local first; cloud only for a request with no system data | As `cloud` |

## Component map

| Component | Where it runs | Talks to the OS through | Data and its owner |
|---|---|---|---|
| Web app (`client/`, Vite + React) | A browser; hosted on Vercel (`vercel.json`) or served by a self-hosted server (`HANNAH_SERVE_CLIENT`, `server/static-client.js`) | Nothing. `window.hannahOS` is absent; the `/system` screen says so and shows no data | Browser storage on the device; optional account sync or encrypted relay (below) |
| Node server (`server/index.js`) | The cloud (Vercel, `vercel.json`) or self-hosted (`docker-compose.yml`, `Dockerfile`). Not installed by any edition | Only when the user points the Intelligence Service at it (`private`/`cloud` mode), over `/v1` | The operator's database |
| Database (`server/db/index.js`) | Wherever `DATABASE_URL` points: Postgres (Supabase, Neon, self-hosted…) or `sqlite:` on a self-hosted server | Not at all | The operator's. See "Data" below |
| Model gateway (`server/gateway.js`, `server/router.js`, `server/providers/catalog.js`: 23 providers, 4 local runtimes) | Inside the server | `/v1/chat/completions` (`server/v1.js`), OpenAI-compatible, for `private`/`cloud` mode | Provider keys sealed in the vault (`server/vault.js`) |
| Agents and AI Workforce (`client/src/services/AgentRuntime.ts`, `server/orchestrate.js`, `server/workforce/`) | The orchestrator on the client; plan/verify model calls and the workforce (bots, teams, routines, server-hosted workspaces in `server/workforce/computers.js`) on the server | Not yet. Workforce jobs for a person's own computer run in the desktop app (`server/workforce/local.js`), not through the broker | Server database, per account |
| Workflows (`server/workflows/`) | Server worker (in-process on a long-running server, cron ticks on serverless) | Not yet. Device and robot steps go through the Action Engine (`server/actions`) to the hub or robot, not to the OS | Server database |
| Desktop app (Electron, `client/electron-hannah-os*.ts`) | User session on Desktop and Developer editions: its `.deb` is baked in (`build.sh --desktop-app-deb`), autostarted (`etc/xdg/autostart/hannah.desktop`), on the dock; also on macOS and Windows without the OS bridge | On Linux only: preload exposes `window.hannahOS`; IPC accepts calls only from the app's own page and only Intelligence Service methods (`client/src/services/hannahOSProtocol.ts`); the main process connects to the user's Intelligence Service socket | Its own local storage; plans and approvals stay with the OS services |
| `/system` screen ("This computer", `client/src/components/SystemPage.tsx`) and chat tools (`client/src/services/HannahOSTools.ts`) | Inside the desktop app | `computer_task` asks the Intelligence Service; `computer_task_approve` runs a plan by the hash the person saw (kept in the app, never from the model) | |
| GNOME integration | Desktop edition | Super+Space runs `hannah-os ask --gui` (`etc/dconf/db/local.d/50-hannah`); `hannah-system.desktop` opens `hannah://system`; Nautilus scripts (ADR 0006) | |
| Mobile companion (Capacitor; `client/android`, `client/ios`, `client/capacitor.config.ts`) | The phone | None directly. It talks to the server over HTTPS; the phone bridge (`server/phone-bridge.js`) lets a signed-in computer ask the paired phone to call or prepare an SMS | On-device agent memory (`client/src/services/MobileAgent.ts`, LanceDB); account sync when signed in |
| Developer SDK (`sdk/js`, `hannah-os/sdk/devices/js`, `robotics/sdk/js`) | Developer machines, any OS | Through the server's APIs (`/v1`, A2A, devices, robots), never the broker | Calls run under the developer key's account; a key cannot approve robot or device changes |
| `hannah` CLI (`cli/hannah.mjs`) | Any machine with Node 20+ | Through the server (login, ask, chat, workflows) | `~/.config/hannah/config.json` (0600) |
| `hannah-os` CLI (`images/mkosi/common/mkosi.extra/usr/bin/hannah-os`, `platform/hannah_os/cli.py`) | Every edition | Directly: the Intelligence Service and broker sockets | |
| Device hub, HANNAH Edge (`hannah-os/runtime/hannah_edge`) | IoT and Industrial editions as `hannah-edge.service` (system service, user `hannah-edge`), with mosquitto on loopback; or by hand on any Linux (`hannah-os/images/systemd/hannah-edge.service`) | Not through the broker. It opens HMAC-signed HTTPS to the server's device registry (`server/devices`); the server's Device Safety Gateway and the hub's own guard check every write | Readings and the last signed configuration on the hub (`/var/lib/hannah-edge/state`); device registry, profiles and history in the server database |
| Robot runtime (`robotics/runtime/hannah_robot`) and Robot OS services (`robot-os/`) | Robot edition: `hannah-robot.service` (user `hannah-robot`) and the `hannah-robot-os.target` units (user `hannah`) | Not through the broker. The runtime opens signed HTTPS to `server/robotics`; Robot OS envelopes go to the Robot OS bridge router (`server/robotics/robot_os_router.js`, `robot-os/docs/API_CONTRACT.md`). Motion passes the onboard safety gateway and motor-controller limits | Robot state on `/var/lib/hannah-robot` and `/var/lib/hannah-robot-os`; black box uploaded to the server (`server/robotics/blackbox*.js`) |
| Developer edition extras | Developer edition | `/opt/hannah-sdk`: `hannah_edge`, `hannah_robot` and `hannah-os/sdk` (`assemble.py`, `add_sdk`); ROS 2 Lyrical desktop (ADR 0011) | |

## Data

- **On the OS, per user:** OS memory in `~/.local/share/hannah/os-memory.sqlite`
  (0600; `hannah_os/memory.py`); secrets are refused, activity kept 30 days by
  default. It is not synced anywhere.
- **On the OS, system:** the broker's audit chain under `/var/lib/hannah`;
  the hub's and robot's state under `/var/lib/...`. All on `/var`, the only
  writable partition of an image.
- **On the server:** accounts, sessions, the key vault, developer keys,
  spending, workforce, workflows, device and robot registries, in the
  operator's database (`server/db/index.js`). Without a database the app works
  on-device only.
- **Between a person's devices:** account sync (namespaces such as
  memories, reminders, chat history, knowledge and settings, live through the
  account's change feed; `client/src/services/AccountSync.ts`,
  `server/accounts.js`, `server/account-changes.js`, [SYNC.md](../SYNC.md)).
  The OS's own memory syncs through `/api/sync/memory`
  (`server/cloud-sync.js`), which only stores AES-256-GCM envelopes encrypted
  with the person's sync passphrase.
- The app's memory and the OS memory are separate stores. Joining them is not
  planned until a privacy design for it exists.

## Migration path

Each step leaves the previous way of using HANNAH working.

1. **Done in code, not run:** the platform (broker, Intelligence Service,
   `hannah-os` CLI) ships in every edition; the desktop app gets the Linux
   bridge and the `/system` screen; the hub and robot runtime become system
   services of the IoT, Industrial and Robot editions instead of hand-installed
   units. The web app, server, mobile apps, SDK and CLI are unchanged.
2. **The server as the OS's model backend:** a user who runs a HANNAH server
   sets the Intelligence Service to `private` mode. This uses the existing
   `/v1` API and router; no server change was needed.
3. **Planned:** workforce and workflow steps that act on a person's HANNAH OS
   computer, delivered to the desktop app as today and then sent to the
   Intelligence Service as that user, so the broker and polkit still decide.
   The server never gets a path to the broker.
4. **Planned:** the phone as an approver for plans on a paired HANNAH OS
   computer, reusing the phone bridge's pairing and signed requests.
5. **Planned:** a self-hosted server packaged for the OS (for example on the
   Developer edition, which already installs Node.js). Today it runs from
   `docker-compose.yml` or from source.
6. **Planned:** the platform services as a snap for the Ubuntu Core form
   (ADR 0003 says the Core form carries `hannah-edge` only).

## Not connected yet

- No edition contains the Node server, the database or the web build.
- The hub and robot runtime don't use the broker; their own safety chains apply.
- The mobile apps and the web app have no OS bridge.
- `client/electron-builder.yml` names no arm64 Linux target (the release
  builds x64), so the Desktop and Developer editions on `uefi-arm64` have no
  app package yet (`hannah-os/images/hardware.json`).
