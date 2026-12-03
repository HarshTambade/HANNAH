# HANNAH email security

A separate service that will watch authorized Gmail and Outlook accounts, explain what looks dangerous, and quarantine confirmed threats reversibly.

**Phase 6 of 10. It connects mailboxes, analyzes new messages, acts on them reversibly, and alerts you in the HANNAH app: on screen, as a desktop or phone notification, and aloud if you choose. It has not been run with a real mailbox or a real reputation key.** What is done and how it was checked: [PROGRESS.md](PROGRESS.md).

## How it fits HANNAH

```
Browser / app ──HANNAH session──► email security (FastAPI, :8100) ──► its own PostgreSQL
                                        │
                                        └─ "whose session is this?" ─► HANNAH server /api/account/status
```

- **Sign-in is HANNAH's.** This service has no passwords. Each request carries the HANNAH session or developer key, and HANNAH says whose it is. If HANNAH can't answer, the request gets 503. A developer key can read but never change protection.
- **Its own process, database and encryption key.** Mailbox tokens don't share a process with `backend/`, which can control the desktop, or a key with the HANNAH server.
- **Adapters behind interfaces** ([ports.py](hannah_email_security/interfaces/ports.py)). Providers, models, reputation services and scanners are replaceable. A model gives an opinion; deterministic code decides.
- **It needs a computer that stays on.** Mailbox monitoring can't run on Vercel functions.

| Folder | Holds |
| --- | --- |
| `api/` | HTTP, sign-in, limits |
| `domain/` | Vocabulary and the normalized email |
| `interfaces/` | What adapters must provide |
| `analysis/` | The checks, the local model and the decision rules |
| `intel/` | Attachment contents, ClamAV, YARA, reputation services, short links |
| `../rules/` | YARA rules |
| `providers/` | Gmail, Outlook, their sign-in and notifications |
| `db/`, `../migrations/` | Tables and their migrations |
| `security/` | Vault, identity, redaction, rate limits |
| `services/` | Mailboxes, sync, push, retention, settings, audit, the durable queue |
| `worker.py` | The process that polls and runs jobs |

## Run

Development, with a HANNAH server that has accounts (`DATABASE_URL`) on port 3001:

```
cd email-security
python -m venv .venv                     # then activate it
pip install -e ".[test]"
python -m hannah_email_security.migrate
uvicorn hannah_email_security.api.app:create_app --factory --port 8100 --no-access-log
python -m hannah_email_security.worker     # in a second terminal
```

Docker: copy `.env.example` to `.env`, set `POSTGRES_PASSWORD` and `EMAIL_SECURITY_VAULT_KEY`, then `docker compose up -d --build`. Every setting is described in [.env.example](.env.example).

## Connect a mailbox

1. **Google:** in a Google Cloud project, enable the Gmail API and create a *web application* OAuth client. Redirect address: `<PUBLIC_URL>/api/v1/oauth/gmail/callback`. Reading Gmail is a restricted permission: add test users, or complete Google's review before a public release.
2. **Microsoft:** in Entra, register a *web* app with the delegated permissions `User.Read` and `Mail.Read`. Redirect address: `<PUBLIC_URL>/api/v1/oauth/outlook/callback`.
3. Put the ids and secrets in `.env`.
4. `POST /api/v1/email-accounts/gmail/connect`, open the address it returns, consent, then send the code shown to `POST /api/v1/email-accounts/complete`.

The code exists because consent alone doesn't prove who is consenting: without it, someone could start a connection and trick you into giving them your mailbox.

**How new mail is found.** The worker asks every `POLL_SECONDS`. With a public https address, Outlook also notifies at once; with a Pub/Sub topic, so does Gmail. A notification only means "look again"; nothing in it is believed. Gmail: everything received except spam and trash. Outlook: the inbox.

**What is kept.** The message, sealed, for the person's `email_content_days` (7 by default). Disconnecting deletes everything except the audit log.

## How an email is judged

1. **Fixed checks** (no network): what the receiving provider recorded for SPF, DKIM and DMARC; who the sender claims to be; where links really go; look-alike names; wording; attachment names; hidden text and text aimed at an AI.
2. **The local model** (Ollama) reads the message and gives an opinion. It has no tools, and its answer must fit a fixed form.
3. **The decision** is plain code ([decision.py](hannah_email_security/analysis/decision.py)). Evidence from at least two kinds of check is needed to recommend quarantine. The model can raise suspicion; it can't confirm a threat or outweigh evidence. An email that tricks the model therefore gains nothing.

Without the model, the fixed checks still count, nothing is called legitimate, and the email is read by the model later.

`confidence_score` says how settled the rules are. It isn't a probability.

**Attachments and links (phase 4).** Each attachment is downloaded into memory, never to disk, and never opened. Its real type, macros, programs inside archives, PDF actions and remote templates are read from its bytes. Then ClamAV and YARA scan it, if configured. Reputation services get only indicators: file hashes, host names, the sending server's address, and links without their query, which often holds personal tokens. Files are never uploaded. A known link-shortening service is asked where its link goes; the destination itself is never opened.

What these find can only add suspicion. A clean answer, a missing record or a failed lookup never makes a message look safer. An attachment that couldn't be checked at all keeps its message from being called legitimate.

| Setting | What it turns on |
| --- | --- |
| `EMAIL_SECURITY_CLAMAV_ADDRESS` | ClamAV. `docker compose --profile clamav up -d`, about 1.5 GB of memory |
| `EMAIL_SECURITY_YARA_RULES_DIR` | YARA, with the rules in `rules/` (`pip install yara-python`) |
| `EMAIL_SECURITY_VIRUSTOTAL_API_KEY` | VirusTotal: links, domains, addresses, file hashes. The free key allows 4 requests a minute and isn't for commercial use |
| `EMAIL_SECURITY_URLHAUS_AUTH_KEY` | abuse.ch URLhaus: malware links and files |
| `EMAIL_SECURITY_ABUSEIPDB_API_KEY` | AbuseIPDB: the sending server. Mail servers are shared, so this is only ever a hint |
| `EMAIL_SECURITY_SAFE_BROWSING_API_KEY` | Google Safe Browsing: links. Google's terms limit its lookup API to non-commercial use |

**The model.** Install [Ollama](https://ollama.com), then `ollama pull qwen3.5:9b`, or set `EMAIL_SECURITY_OLLAMA_MODEL` to another. Models that Ollama runs in the cloud are refused, because whole emails are sent to the model.

**Measure it.** `python -m evaluation.run --model qwen3.5:9b`. The 50 emails are invented, by the same author as the rules, so the results say the parts work together. They don't say how well real mail is judged.

## What happens to an email (phase 5)

| The analysis says | HANNAH |
| --- | --- |
| Confirmed threat | Quarantines it, if automatic quarantine is on and protection is allowed; otherwise flags it. Alerts you. Blocks its sender for 90 days, unless the address may have been forged |
| Suspicious | Flags it ("HANNAH Suspicious" label in Gmail, category in Outlook) and alerts you |
| Uncertain | Flags it and asks you to review it; or holds it in quarantine for review, if you chose that (`uncertain_email_policy: review_quarantine`) |
| Nothing found | Leaves it alone |

**Quarantine** is a "HANNAH Quarantine" label that replaces the inbox (Gmail), or a "HANNAH Quarantine" folder (Outlook). What changed is saved before anything changes, so releasing puts back exactly that: labels, the original folder. HANNAH never deletes; "delete" moves to the mailbox's bin. Once you release an email, HANNAH won't quarantine it again by itself.

**Permissions.** Connecting asks only to read. To let HANNAH act, connect again with `{"protection": true}`: Gmail `gmail.modify`, Outlook `Mail.ReadWrite`. With `{"filters": true}` it can also create Gmail filters or Outlook rules for blocked senders: `gmail.settings.basic`, `MailboxSettings.ReadWrite`. Without these, threats are flagged in HANNAH and you are told what wasn't done.

**Blocks.** You can block a sender address, a domain, a link's host or a file. A domain everyone uses (gmail.com), a well-known company's domain and link shorteners can't be blocked, only single addresses. A sending server's address can be blocked for at most 30 days, and only counts as a sign: mail servers are shared.

**Off switches.** `automatic_quarantine_enabled: false` in your settings; `EMAIL_SECURITY_AUTOMATION_DISABLED=true` for everyone on the server.

## Alerts (phase 6)

The HANNAH app reaches this service through HANNAH's own server: set `EMAIL_SECURITY_URL` in `server/.env`, and here `EMAIL_SECURITY_TRUSTED_PROXIES` to the HANNAH server's address and `EMAIL_SECURITY_ALLOWED_ORIGINS` to the app's. The server passes on only the person's own HANNAH sign-in.

Each alert says what the email was (subject, sender, the mailbox it reached), what it looks like, how sure HANNAH is, why, the evidence, what HANNAH did, and what to do next. You can acknowledge it, or release a quarantined email from it.

| Severity | Shown in the app | Desktop or phone notification | Spoken |
| --- | --- | --- | --- |
| Critical, high | Yes | Yes | If you turned on voice alerts and the app's voice |
| Medium | Yes | Yes | No |
| Low, info | Yes | No | No |

`alert_preferences` changes this: `minimum_severity`, `desktop`, `android` (off by default), `voice` (off by default), `daily_summary` and `daily_summary_hour_utc`. Each alert goes to one device only, so you aren't told twice.

**What is never shown or said.** A notification on a lock screen and a spoken alert leave out every number of four digits or more, and the voice says neither the subject nor the address: a subject can hold a one-time code. The app shows the subject with codes hidden.

**Daily summary**: once a day after `daily_summary_hour_utc`, what the last 24 hours brought. Also at `GET /api/v1/reports/daily`.

## Dashboard (phase 7)

The HANNAH app has an **Email security** screen (`/email-security`, in the app's menu). It needs a HANNAH account and the forwarding set up above; on a server without this service it says so.

| Tab | What it shows and does |
| --- | --- |
| Overview | Figures for 7, 30 or 90 days: checked, fine, suspicious, phishing and scams, malware, in quarantine, blocks, waiting for review, released as not a threat, open alerts. A daily trend. Open alerts and the mailboxes. |
| Incoming | Checked mail, newest first, per mailbox. For one email: the verdict, the evidence, the sender checks (SPF, DKIM, DMARC), the domains its links go to, attachments and their scans, what HANNAH did. Check again, quarantine, release. |
| Quarantine | Quarantined, released, binned and failed. Release, release as not a threat, report as a threat, move to the bin, each confirmed first. Threats and doubtful mail that aren't in quarantine. |
| Blocks | Blocked senders, domains and the rest; add and remove blocks. What was seen in harmful mail. |
| Scanners | Attachments and their results; link domains and their reputation; which scanners and reputation services this server has. |
| History | Today's report, every alert, the audit log. |
| Settings | Connect Gmail or Outlook with the permissions you choose, check now, disconnect. Protection, alerts, privacy and retention. |

**Nothing from an email is rendered.** The screen shows what HANNAH concluded, as text. No email HTML, no images, and no link from an email can be clicked: links appear only as their domain.

**Connecting from the app.** Set `EMAIL_SECURITY_CONNECT_RETURN_URL` to the app's `/email-security` page. After the provider's sign-in, the browser comes back there with a one-time code after the `#` (never sent to a server by the browser), and the page finishes the connection for the signed-in person. Without it, the provider's page shows a code to paste under Settings.

New routes: `GET /api/v1/analytics/overview?days=`, `GET /api/v1/analytics/threat-trends?days=` (1–365), `GET /api/v1/attachments?status=`, `GET /api/v1/urls`, `GET /api/v1/integrations/status`. Periods count when HANNAH received an email, not the date its sender wrote in it.

## Test

```
pytest
# also on PostgreSQL; the database is wiped, so its name must end in _test
EMAIL_SECURITY_TEST_POSTGRES_URL=postgresql+psycopg://user:pass@127.0.0.1:5432/emailsec_test pytest
```

## API

| Route | Who |
| --- | --- |
| `GET /health/live`, `GET /health/ready` | Anyone |
| `GET /api/v1/email-accounts`, `GET /api/v1/email-accounts/{id}` | Session or developer key |
| `POST /api/v1/email-accounts/{gmail,outlook}/connect`, `POST /api/v1/email-accounts/complete` | Signed-in person |
| `POST /api/v1/email-accounts/{id}/sync`, `DELETE /api/v1/email-accounts/{id}` | Signed-in person |
| `GET /api/v1/emails`, `GET /api/v1/emails/{id}`, `GET /api/v1/emails/{id}/analysis` | Session or developer key |
| `POST /api/v1/emails/{id}/analyze` | Signed-in person |
| `GET /api/v1/integrations/local-model` | Session or developer key |
| `GET /api/v1/quarantine`, `GET /api/v1/threats`, `GET /api/v1/threats/{email_id}`, `GET /api/v1/threat-indicators` | Session or developer key |
| `POST /api/v1/quarantine/{id}/release`, `/report`, `/delete`; `POST /api/v1/emails/{id}/quarantine` | Signed-in person |
| `POST /api/v1/threat-indicators/block`, `DELETE /api/v1/threat-indicators/{id}` | Signed-in person |
| `GET /api/v1/alerts`, `POST /api/v1/alerts/claim`, `GET /api/v1/reports/daily` | Session or developer key |
| `POST /api/v1/alerts/{id}/acknowledge` | Signed-in person |
| `GET /api/v1/oauth/{provider}/callback` | Single-use state |
| `POST /api/v1/webhooks/gmail`, `POST /api/v1/webhooks/outlook` | Google's signature; the channel's secret |
| `GET /api/v1/settings/security` | Session or developer key |
| `PATCH /api/v1/settings/security` | Signed-in person |
| `GET /api/v1/audit-logs` | Session or developer key |
| `GET /api/v1/analytics/overview`, `/analytics/threat-trends`, `/attachments`, `/urls`, `/integrations/status` | Session or developer key |

The specification's other routes don't exist yet. They answer 404 until the phase that builds them.
