# Email security: progress

PROPOSED, IN_PROGRESS, IMPLEMENTED (code exists, not proven), VERIFIED (run, with evidence) or FAILED.

Updated 2026-12-03.

## Phase 1: foundation

Evidence: **T** = `pytest` on SQLite and PostgreSQL 16 (Windows, Python 3.13; 156 passed, 1 skipped). **L** = the Docker stack against a real HANNAH server, 2026-11-29.

| Feature | Status | Evidence |
| --- | --- | --- |
| Configuration that refuses unsafe production settings | VERIFIED | T: `test_foundation.py` |
| Migration 0001: 13 specified tables and `jobs`; up, down, models match | VERIFIED | T: `test_database.py`; L |
| Constraints: no duplicate message, one open quarantine, IP block needs an end date, per-person isolation | VERIFIED | T: `test_database.py` |
| Sign-in through HANNAH: session, developer key, cookie origin check, sign-out, HANNAH down | VERIFIED | T: `test_api.py`; L (HANNAH down: T only) |
| Token vault: binding, tampering, rotation | VERIFIED | T: `test_foundation.py` |
| Security settings and audit saved together | VERIFIED | T: `test_api.py`; L |
| Durable queue: idempotent, leases, retry, dead letters, 8 concurrent workers | VERIFIED | T: `test_database.py` (concurrency: PostgreSQL) |
| Redaction and structured logs | VERIFIED | T; L: no token, key or password in the container logs |
| Rate and body limits, security headers, error handling | VERIFIED | T: `test_api.py` |
| Docker image and compose: unprivileged, read-only, database outage and recovery | VERIFIED | L |
| Interfaces for models, reputation, scanners, responses, notifications | IMPLEMENTED | Definitions only; nothing uses them yet |
| Operator's emergency switch | IMPLEMENTED | Read and shown; there is no automation for it to stop yet |
| CI workflow | IMPLEMENTED | Written, not run on GitHub |

## Phase 2: Gmail and Outlook

Evidence: **S** = tests against simulated Google and Microsoft servers, on SQLite and PostgreSQL 16 (414 passed, 1 skipped, all phases; 32 deliberate breakages of the code, all caught). **L2** = API and worker containers with a real HANNAH server and the real Google and Microsoft addresses, 2026-11-29, with dummy clients that the providers refused.

**No real mailbox has been connected.** Features that depend on a provider's real behaviour stay IMPLEMENTED until one is.

| Feature | Status | Evidence |
| --- | --- | --- |
| Gmail sign-in, history sync, catch-up, message reading | IMPLEMENTED | S; L2 for the refused sign-in and refused refresh |
| Outlook sign-in, delta sync, catch-up, message reading | IMPLEMENTED | S; L2 for the refused sign-in |
| Gmail Pub/Sub notifications and watch renewal | IMPLEMENTED | S, with real RSA signatures |
| Outlook notifications, lifecycle and renewal | IMPLEMENTED | S; L2 for the address check |
| Token refresh, rotation, races, withdrawn permission, reconnecting | IMPLEMENTED | S |
| PKCE, single-use state, protection against taking someone's consent | VERIFIED | S (this service's own logic); L2 for single use |
| Sealed tokens and content; none in jobs, audit or logs | VERIFIED | S; L2 |
| Tokens go only to the providers' own addresses | VERIFIED | S |
| No duplicates, no losses: repeats, crashes, concurrent syncs, outages, rate limits | VERIFIED | S (this service's own logic) |
| Messages that can't be read are counted and audited; unchecked is never shown as safe | VERIFIED | S |
| Normalization of damaged and hostile messages | VERIFIED | S: 6,000 damaged messages |
| Isolation between people; developer keys can't connect or disconnect | VERIFIED | S |
| Disconnecting; retention of content, analysis, audit, jobs | VERIFIED | S; L2 for disconnecting |
| Worker: scheduling, leases, clean stop; migration 0002 on a database with data | VERIFIED | S; L2 |

## Phase 3: analysis

Evidence: **A** = `test_analysis.py` on SQLite and PostgreSQL 16 (682 passed, 1 skipped, all phases), and 35 deliberate breakages: 34 caught; the other showed a redundant limit, now removed. **M** = `evaluation/run.py` with the real `qwen3.5:9b` (Q4_K_M, CPU), 2026-11-29. **L3** = API and worker containers with the real model, 2026-11-29.

| Feature | Status | Evidence |
| --- | --- | --- |
| Text, hidden text and every kind of link from HTML; hostile and damaged HTML | VERIFIED | A |
| Link signs: look-alikes, homographs, IP addresses, hidden hosts, text mismatch | VERIFIED | A |
| SPF, DKIM and DMARC from the provider's own lines; forged lines ignored | IMPLEMENTED | A, with header samples written from documentation. Needs real Gmail and Outlook mail |
| Sender identity signs | VERIFIED | A |
| Wording and attachment-name signs; text aimed at an AI | VERIFIED | A |
| Decision rules: the model never confirms, never clears evidence | VERIFIED | A: every label and confidence |
| Ollama adapter: configurable, fixed answer form, no cloud models, codes hidden | VERIFIED | A; M; L3 |
| Explanations, confidence, evidence, recommended action | VERIFIED | A; M |
| Without the model: fixed checks count, the model follows | VERIFIED | A; L3 |
| Analysis jobs in their own lane; repeat analysis; isolation | VERIFIED | A |
| Detection quality on real mail | PROPOSED | Not measured. No real mail has been analyzed |

Measured on 50 invented emails (25 threats, 20 ordinary, 5 not decidable):

| | Fixed checks only | With qwen3.5:9b |
| --- | --- | --- |
| Threats flagged | 24/25 | 25/25 |
| Ordinary mail flagged | 0/20 | 0/20 |
| Ordinary mail recognized as such | 0/20 (by design) | 20/20 |
| Undecidable mail handled | 5/5 | 5/5 |
| Quarantine recommended | 8, all threats | 8, all threats |
| Seconds per email | under 0.1 | median 31, longest 51 |

## Phase 4: threat intelligence

Evidence: **I** = `test_intel.py` with simulated reputation services, a simulated clamd and the real YARA rules, on SQLite and PostgreSQL 16; all phases on Windows and on Linux with Python 3.12: 774 passed, 1 skipped. 34 deliberate breakages: all caught, two only after tests were added for them. **C** = the real ClamAV 1.5.5 (signatures of 2026-11-29) in Docker, 2026-12-03. **L4** = the API and worker containers with the real ClamAV and the YARA rules.

| Feature | Status | Evidence |
| --- | --- | --- |
| SHA-256, real file type, type mismatch | VERIFIED | I |
| Archives: programs inside, password locks, path escapes, bombs | VERIFIED | I |
| Office macros (also hidden in .docx), remote templates; PDF scripts, launch actions and their links; RTF objects; credential pages | VERIFIED | I, on files built for the tests |
| ClamAV over its own protocol | VERIFIED | I; C: the EICAR test file alone and zipped, a clean PDF; L4 |
| YARA, also inside Office documents | VERIFIED | I; L4 |
| Attachment download: Gmail by part number, Outlook by immutable id | IMPLEMENTED | I, simulated. Needs real mailboxes |
| VirusTotal, URLhaus, AbuseIPDB, Safe Browsing | IMPLEMENTED | I, simulated from their documented answers. No key was available |
| Cache, pace per service, failures never kept, shared indicators | VERIFIED | I |
| Only indicators leave; links without their query; keys only to their own service | VERIFIED | I |
| Short links asked of the service only, by HEAD, public addresses only | VERIFIED | I; L4 for a real bit.ly answer |
| Sender reputation and history | VERIFIED | I |
| Nothing found here makes a message look safer; an unchecked attachment blocks "legitimate" | VERIFIED | I |
| Migration 0003 up, down, models match | VERIFIED | I |

## Phase 5: automated response

Evidence: **R** = `test_response.py` against simulated Gmail and Outlook mailboxes that check what they are sent; all phases on Windows (SQLite) and on Linux with Python 3.12 and PostgreSQL 16: 879 passed, 2 skipped. 34 deliberate breakages: all caught, seven only after tests were added for them. **L5** = the containers, 2026-12-03, upgrading a PostgreSQL database with blocks and quarantine rows to migration 0004.

| Feature | Status | Evidence |
| --- | --- | --- |
| Response policy: quarantine, flag, review, nothing | VERIFIED | R |
| Quarantine in Gmail (label) and Outlook (folder), verified after the change | IMPLEMENTED | R, simulated. Needs real mailboxes |
| Exact release; a crash between change and record loses nothing | IMPLEMENTED | R, simulated |
| Flags in Gmail and Outlook; HANNAH-only flags without permission | IMPLEMENTED | R, simulated |
| Gmail filters and Outlook rules for blocks, removed on unblock | IMPLEMENTED | R, simulated |
| Separate, opt-in permissions; read-only stays read-only | VERIFIED | R: the scopes asked for, and no change is sent without them |
| A person's release is final; only a person releases, deletes, blocks | VERIFIED | R |
| Never a permanent delete; the bin only | VERIFIED | R |
| Blocks: what can't be blocked, IP blocks short and only a sign, expiry, per person | VERIFIED | R |
| Automatic sender block after a confirmed threat, never a forged sender | VERIFIED | R |
| Alerts recorded for every action and every failure to act | VERIFIED | R. Sending them is phase 6 |
| Audit records for every change | VERIFIED | R |
| Off switches: per person and for the server | VERIFIED | R |
| Migration 0004 on a database with data | VERIFIED | R; L5 |

## Phase 6: alerts

Evidence: **A6** = `test_alerts.py`; all phases on Windows with SQLite and PostgreSQL 16: 916 passed, 2 skipped. HANNAH's server: `server/email-security.test.js` (8 tests) pass; its whole suite on Windows fails the same 67 tests with and without this change (they start `python3` or need Linux), none new. The app: `EmailSecurity.test.ts` (4), typecheck and lint pass; its whole suite fails the same 5 Unix-socket tests with and without this change. Deliberate breakages: 23 in all, caught except one check that has a second check behind it (the forwarder's `..` test). **L6** = the real HANNAH server forwarding to the real email service with a real HANNAH sign-in, 2026-12-03.

| Feature | Status | Evidence |
| --- | --- | --- |
| Alerts with every field the specification lists | VERIFIED | A6; L6 |
| Severity and personal preferences decide where an alert goes | VERIFIED | A6 |
| One device per alert, also when two ask at once | VERIFIED | A6, the race forced on PostgreSQL; L6 |
| No codes or numbers on a lock screen or spoken; no subject or address spoken | VERIFIED | A6; L6 |
| Acknowledging, by a signed-in person; releasing closes the alert | VERIFIED | A6; L6, through HANNAH's cookie check |
| Daily summary and `/reports/daily` | VERIFIED | A6 |
| HANNAH's server forwards only the person's own sign-in, only to /api/v1, no redirects | VERIFIED | server tests; L6 |
| A forwarded caller address only from a named proxy | VERIFIED | A6 |
| The app: toast, desktop and Android notifications, spoken alerts | IMPLEMENTED | Client tests and typecheck. Not yet seen in a running app on a desktop or a phone |

## Phase 7: security dashboard

Evidence: **D7** = `test_dashboard.py` (8 tests); all phases on Windows with SQLite (660 passed) and on Linux with Python 3.12 and PostgreSQL 16 (932 passed, 2 skipped: no ClamAV daemon, and the case that needs SQLite). The app: `EmailSecurity.test.ts` (6) and `EmailSecurityPage.test.ts` (7), typecheck and lint pass; the whole client suite fails only the same 5 Unix-socket tests as before. Deliberate breakages: 10, all caught (rendering an explanation as HTML, links from domains, info evidence shown, sender-check wording, trend scale, connect-code anchoring, and the code masking in each of four answers). **L7** = the built app served by the real HANNAH server, the real email service behind it, a real HANNAH sign-in cookie, driven in headless Chrome, 2026-12-03: every tab, an email whose subject, explanation and evidence hold a link, an image and a one-time code.

| Feature | Status | Evidence |
| --- | --- | --- |
| Overview: the ten figures for 7/30/90 days, a daily trend, open alerts, mailboxes | VERIFIED | D7; L7 |
| Incoming mail and one email's verdict, evidence, sender checks, link domains, attachments, actions | VERIFIED | Client tests; L7 |
| Quarantine: release, not a threat, report, bin, each confirmed; suspicious and to review | IMPLEMENTED | Client call tests; L7 shows them. Releasing needs a real mailbox |
| Blocks: senders, domains, others; add and remove | VERIFIED | L7: added, removed, audited as the person, through HANNAH's cookie and origin checks |
| Scanners: attachments, link domains, which services the server has | VERIFIED | D7; L7 |
| History: today's report, alerts, the audit log | VERIFIED | L7 |
| Settings: protection, alerts, privacy, retention | VERIFIED | L7: a change saved and still there after a reload |
| Connecting a mailbox from the app; the code coming back after the `#` | IMPLEMENTED | L7: a code after the `#` is sent once, removed from the address bar, and a refusal shown, on a fresh load and on a `#` change. A real provider sign-in still needs OAuth apps |
| Nothing from an email rendered: no HTML, images or clickable links | VERIFIED | Client tests; L7: no link, image or script element, no request to the email's sites |
| No one-time code from a subject in any answer | VERIFIED | D7 for each of the seven answers that carry a subject; L7 |

Found by L7 and fixed: the email list, the email, quarantine and threats showed a one-time code from the subject in full (alerts already hid it). Every answer's subject now goes through the same masking.

## Later phases

| Phase | Status |
| --- | --- |
| 8 Advanced detection | PROPOSED |
| 9 Voice | PROPOSED |
| 10 Hardening | PROPOSED |

## Decisions

- **The queue is in the database, not Redis and Celery.** The specification allows an equivalent. A job is saved with the email it is about, and Celery doesn't support Windows.
- **Separate OAuth from HANNAH's calendar and email connection.** That one allows one account per provider and asks for compose and send permission. Monitoring needs several accounts and read-only first.
- **`user_id` on `threat_indicators` and `sender_reputation`**, or one person's block would apply to everyone. `audit_logs.detail` records what changed.
- **URL indicators are stored as hashes** and full links are sealed: links often carry personal tokens.

- **Signing in to a mailbox has a second step** (a code), so that nobody can take another person's consent.
- **Gmail part numbers, not attachment ids, are stored**, because Gmail's ids change with every request. Outlook uses immutable ids, because quarantine will move messages.

## Known limits

- Outlook: only the inbox is watched. A mailbox rule that moves a message elsewhere hides it from this service.
- A catch-up reads at most about 5,000 messages. More is recorded in the audit log.
- Disconnecting Gmail withdraws Google's whole grant, so another HANNAH account using the same mailbox must connect again. Microsoft has no such call; the person is told where to do it.
- Files are scanned by contents, never run in a sandbox. Encrypted archives and compressed objects inside PDFs only partly can be read.
- One dangerous attachment alone gets a warning. Quarantine needs a second kind of evidence, such as ClamAV or a reputation service.
- Without a ClamAV or reputation key, attachments are "unverified": looked at, nothing found, nobody vouching.
- Rate limits for reputation services are per worker process.
- Related messages aren't searched for and quarantined yet (phase 8).
- If a person moves a quarantined message themselves, HANNAH's record still says quarantined until they release it there.
- The app asks for new alerts every 30 seconds while it is open; a closed app is told nothing. There is no push service.
- Android notifications need the app's notification permission, which this never asks for on its own.
- While the model is unavailable, every retry downloads the attachments and asks the services again (answers are cached).
- The brand list is short and the wording rules are English with a little Hindi. Other languages depend on the model.
- Only the first 6,000 characters go to the model. The fixed checks read up to 200,000.
- A 9B model on a CPU judges about two emails a minute. A busy mailbox will fall behind; the fixed checks don't.

- Rate limits are per process.
- A signed-out session can still read for up to 15 seconds. It can't change anything.
- Dependencies have version ranges, not a lock file.
- Removing a HANNAH account doesn't yet remove this service's copy of its data.
- Code masking only hides codes next to a word that says what they are (code, OTP, PIN, password). A bare number in a subject is shown.
- The dashboard asks again when a tab is opened; it doesn't update by itself while open.
- Link domains are listed, never full links. Seeing exactly where a link goes needs the email in Gmail or Outlook.
