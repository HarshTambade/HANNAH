# Sync across your devices

Signed in, HANNAH is the same on the web app, the desktop app and the phone apps: the same memories, chats, knowledge and preferences. A change on one device shows on the others within a few seconds.

Sync needs an account on a server with a database (see [Accounts and your own database](../README.md#accounts-and-your-own-database)). Signed out, everything stays on the device.

## How it works

- **Namespaces.** Data that follows you is grouped into namespaces (memories, reminders, knowledge, and so on). Each is stored in your account as one document with a version (`GET`/`PUT /api/account/data/:namespace`, [`server/accounts.js`](../server/accounts.js)). A write names the version it read; if another device wrote first, the server refuses it (409) and the device reads again and merges.
- **Three-way merge.** Each device keeps the copy from its last sync. Something added or changed on one side is kept; something deleted on one side and unchanged on the other is deleted; when both sides changed the same item, the newer one wins. Code: [`client/src/services/AccountSync.ts`](../client/src/services/AccountSync.ts).
- **Live.** Every account write bumps the account's change sequence in the same database transaction (device tasks and approvals bump it too). While HANNAH is open and visible, each device keeps one request open to `GET /api/account/changes?since=<seq>`: the server checks the database every 1.5 seconds and answers as soon as something changed (or after 25 seconds with nothing new), naming the namespaces that changed. The device syncs exactly those. Code: [`server/account-changes.js`](../server/account-changes.js).
  - It uses only the database, so it works the same on Vercel (many serverless instances, no sticky sessions) and on one self-hosted server (SQLite, PGlite or Postgres). No WebSocket.
  - It pauses while HANNAH is in the background or offline, and catches up at once when you come back. After an error it waits 2, 5, 15, 30, then 60 seconds before trying again.
- **Pushing changes.** A change made on a device is sent about 1.5 seconds after it happens (at most 10 seconds when changes keep coming).
- **Fallback.** A full sync still runs at start, every 5 minutes while HANNAH is visible, and when you leave it. On a server without the change feed (an older version) this is all that runs.
- **Size.** The server takes up to 1 MB per namespace. A list that grows past that (knowledge documents, project chats) keeps what the account already holds and adds this device's newest items that fit; the rest stay on the device that has them and are shown as "kept on this device only". If a device's own storage is full, sync says so and leaves that namespace as it was instead of treating what it couldn't save as deleted.
- **Status.** Settings → Account → Sync shows whether live sync is connected, when each namespace last synced, how many items it has, and any error.

## What syncs, and what stays on this device

Every `hannah.*` key the web app keeps in browser storage is in one of three groups.

### Syncs to your account

| Namespace | Keys | Merge | Notes |
| --- | --- | --- | --- |
| `memories` | `hannah.memory.v1` | by id, newest `updatedAt` | up to 500 |
| `reminders` | `hannah.reminders.v1` | by id | up to 200 |
| `chatHistory` | `hannah.chat.history.v1` | by id | the newest 200 messages |
| `projects`, `projectChats` | `hannah.projects.v1`, `hannah.projectChats.v1` | by id | 50 projects, 40 chats |
| `automations`, `automationSchedules` | `hannah.tasks.v1` (saved automations only), `hannah.automations.v1` | by id | plain tasks in the same list stay on the device |
| `communitySkills` | `hannah.communitySkills.v1` | by skill id | up to 50 |
| `knowledge` | `hannah.knowledge.v1` | by document id | newest documents that fit in 1 MB; the rest stay here |
| `graphEntities`, `graphRelationships` | `hannah.pkg.entities.v1`, `hannah.pkg.relationships.v1` | by id | the personal knowledge graph; 1,000 entities, 2,000 links |
| `personalization` | `hannah.personalization.v1` | by id | style feedback (liked and edited replies); the newest 200 |
| `userModel` | `hannah.userModel` | per key | what HANNAH has learned about you from long-term memories |
| `settings` | `hannah.budget.dailyUsd`, `hannah.guardian.strictness.v1`, `hannah.cloudProvider`, `hannah.cloudModel:*`, `hannah.cloudModel.chosen:*`, `hannah.voiceEnabled`, `hannah.voice.settings.v1`, `hannah.speechLanguage`, `hannah.specialists.v1`, `hannah.chat.team`, `hannah.routing.v1`, `hannah.chat.current.v1` | per key | the cloud provider and the model you chose for each provider |
| `preferences` | `hannah.memory.settings.v1`, `hannah.companion.prefs`, `hannah.companion.lastShown`, `hannah.briefing.v1` | per key | memory on/off and categories, how the companion shows, the daily briefing's sections and place |
| `plugins` | `hannah.plugins.v1` | by plugin id | manifests only; a manifest declares no secrets. Whether a plugin is switched on is decided on each device: one installed elsewhere that asks for any permission arrives switched off |
| `marketplace` | `hannah.marketplace.v1` | per key | installed marketplace agents and skills, the active agent |
| `connectors` | `hannah.connectors.v1` | by id | **only** id, name, address, sign-in type, tool list and when it was added. Client ids, client secrets and tokens stay on the device that signed in; on another device the connector shows **Sign in again** (one that needs no sign-in works at once). A device's sign-in is only used with the address it signed in to: if the address changes on another device, this one signs in again. A connector you added by address that needs no sign-in, or whose address has a query, `#` part or user name, stays on its device, because its address can be its key |
| `researchHistory` | `hannah.research.history.v1` | by id | the newest 30 research results |

Tasks across devices and approvals (`/api/account/tasks`, [`server/device-tasks.js`](../server/device-tasks.js)) and run records (`/api/account/runs`) live in the account database already. Live sync tells your other devices the moment a task or approval changes, so an approval asked on the laptop shows on the phone within seconds. Requests between devices (`deviceRequests`) and the device list (`devices`: new devices, renames, sign-outs, capability changes, not heartbeats) bump it in the same transaction as the write, so a request reaches the other device within seconds; run records are still checked on their own schedule.

### Secret: never synced

| Keys | What |
| --- | --- |
| `hannah.session.apiToken`, `hannah.session.groqKey` | the operator token and the Groq key for this tab |
| `hannah.account.v1` | your sign-in on this device (the phone and desktop apps keep their session token here) |
| `hannah.rememberedKey.v1` | the hint for a provider key the server keeps in an HttpOnly cookie |
| `hannah.credentials.v1` | the credential broker's store |
| tokens inside `hannah.connectors.v1`, `hannah.connectors.pending` | connector sign-ins and the sign-in in progress |
| `hannah.pap.sessions.v1`, `hannah.pap.pending.v1` | sign-ins to PAP services and the one in progress |
| `hannah.phoneBridge.v1`, `hannah.phoneBridge.nonces` | which phone is paired and its key fingerprint |

Provider keys saved to your account are in the server's encrypted vault, not in a namespace, and are never sent to a device.

### Stays on this device

| Keys | Why |
| --- | --- |
| `hannah.device.v1`, `hannah.deviceTasks.enabled` | this device's id and name, and whether it shares tasks |
| `hannah.hardware.v1`, `hannah.advisor.needs.v1`, `hannah.ollamaModel`, `hannah.chat.mode` | what this computer can run, and on-device models |
| `hannah.wakeWord.enabled`, `hannah.voiceLaunch` | the microphone and wake word are per device |
| `hannah.perception.consent`, `hannah.perception.log`, `hannah.perception.*`, `hannah.memoryConsent.v1`, `hannah.permissions.v1`, `hannah.ageConsent.v1` | consent and permissions are given on each device |
| `hannah.textSize`, `hannah.companion.window.view`, `hannah.home.cardsHidden.v1`, `hannah.home.companionHidden.v1`, `hannah.chat.searchMode`, `hannah.chat.draft`, `hannah.workflowTestData.*` | screen layout and what's being typed |
| `hannah.diagnostics.v1`, `hannah.diagnostics.boot.v1`, `hannah.metrics.v1`, `hannah.usage.turns.v1`, `hannah.activation.v1`, `hannah.reportedContent.v1` | this device's diagnostics and counters |
| `hannah.guardian.log.v1`, `hannah.sideEffects.v1`, `hannah.configAudit.v1`, `hannah.typedrails.v1`, `hannah.agentkernel.v1`, `hannah.physicalVerification.v1`, `hannah.killswitch.v1` | this device's safety records and its own emergency stop (the account-wide pause is on the server) |
| `hannah.agentRuns.v1`, `hannah.teamRuns.v1`, `hannah.automation-runs.v1`, `hannah.orchestration.v1`, `hannah.taskRuns.versions.v1` | run history on this device; runs you follow from other devices go through the account's task and run records |
| `hannah.emotional.v1`, `hannah.intervention.v1`, `hannah.intervention.threshold.v1`, `hannah.dreamlog.v1`, `hannah.sharedActivity.v1` | short-lived, in-session estimates; not worth carrying between devices |
| `hannah.connections.v1`, `hannah.robots.v1`, `hannah.devices.v1`, `hannah.cloudhome.v1` | copies of what the server already holds for your account, or which server this app talks to |
| `hannah.aaif.docs.v1`, `hannah.aaif.versions.v1`, `hannah.edgetune.health.v1`, `hannah.edgetune.versions.v1` | library modules no screen uses yet |
| `hannah.os.firstRun.done.v1`, `hannah.os.firstRun.step.v1`, `hannah.onboarding.v1`, `hannah.update.dismissed`, `hannah.codeRunner.pythonLoaded`, `hannah.dev.chaos.enabled` | setup and developer state of this install |
| `hannah.sync.base.*`, `hannah.sync.status.v1` | sync's own bookkeeping |

Adding a key: put it in a namespace in both `SYNC_NAMESPACES` lists ([`AccountSync.ts`](../client/src/services/AccountSync.ts) and [`server/accounts.js`](../server/accounts.js); a test checks they match), or add it to a table above. Never put a secret in a namespace.

## Other sync paths

- **HANNAH OS memory** syncs end-to-end encrypted through `GET`/`POST /api/sync/memory` ([`server/cloud-sync.js`](../server/cloud-sync.js)); see [SYNC_PRIVACY.md](./SYNC_PRIVACY.md). That endpoint is kept for it.
- The passphrase-encrypted relay (`server/sync-relay.js`) and the app's modules for it (`SyncService`, `CRDTSyncProvider`, `memorySync`) were removed: no screen used them, and account sync is the one path the app uses.
