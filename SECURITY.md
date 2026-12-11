# Security policy

HANNAH can read your files, use your apps, send messages, run code and drive robots, so a security bug here can hurt someone. Thank you for reporting one privately.

## Reporting a vulnerability

**Don't open a public issue, discussion or pull request with exploit details.**

1. Use GitHub's private vulnerability reporting: open the repository's **Security** tab and choose **Report a vulnerability** ([direct link](https://github.com/HarshTambade/HANNAH/security/advisories/new)).
2. If that button isn't available, contact the maintainer ([@HarshTambade](https://github.com/HarshTambade)) through the GitHub profile and ask for a private channel. Send only a one-line summary until you have one.

Please include:

- the component (web app, server, desktop or mobile app, Python fallback, HANNAH OS, Robot OS, robotics runtime, device hub, CLI or SDK) and the version or commit;
- the steps to reproduce, and what an attacker gains;
- whether it needs an account, an access token, a paired device or physical access.

Never include live API keys, access tokens, private conversations or anyone's personal data. Test against your own local instance, not the hosted site or other people's accounts.

## What to expect

This is a small project maintained by one person, so these are goals, not guarantees:

| Step | Target |
| --- | --- |
| Acknowledge the report | 3 working days |
| First assessment (confirmed or not, severity) | 10 working days |
| Fix for a confirmed critical or high issue | 30 days, sooner when it is exploited |

You'll be kept up to date, credited in the advisory and the changelog unless you'd rather not be, and told before anything is published. Please give us the time above before disclosing.

## Supported versions

Fixes go into `main` and the next release. Only the latest release gets security fixes; older versions are not patched.

| Version | Supported |
| --- | --- |
| Latest release ([releases](https://github.com/HarshTambade/HANNAH/releases/latest)) | Yes |
| `main` | Yes |
| Anything older | No: update to the latest release |

HANNAH OS and HANNAH Robot OS have no released images yet; report issues in them against `main`.

## In scope

Anything that breaks one of HANNAH's promises is a vulnerability, for example:

- a tool call, device action, message or robot command that runs **without the Guardian's check or without your approval** where one is required, including through prompt injection from a web page, file, email, chat message or tool result;
- reading or changing another person's account, conversations, memories, files, vault entries, devices or robots;
- leaking provider keys, access tokens, vault contents or chat text (to logs, error tracking, other users or third parties);
- bypassing the robot Safety Gateway, an emergency stop, speed or zone limits, or signed-update and signed-package checks;
- server-side request forgery, path traversal, command or SQL injection, cross-site scripting, unsafe deserialisation, sandbox escapes in the code runners;
- supply-chain problems in this repository (a dependency, build script, workflow or release artifact that can be tampered with).

## Out of scope

- Behaviour of a model provider (Groq, OpenAI, Anthropic, Google and others) or of a self-hosted model you configured.
- A model giving a wrong, rude or unsafe **answer** with no action taken: please open a normal issue, or add a case to [`redteam/attacks.yaml`](./redteam/attacks.yaml).
- Attacks that need a device you already fully control (root on your own computer, an unlocked phone in your hand).
- Missing hardening headers or best practices with no demonstrated impact, and reports from automated scanners without a working proof.
- Denial of service by sending huge amounts of traffic.

## How HANNAH is secured

- [Permission and trust model](./docs/security/PERMISSION_AND_TRUST_MODEL.md)
- [Robotics security architecture](./docs/robotics/SECURITY_ARCHITECTURE.md) and [Safety Gateway](./docs/robotics/SAFETY_GATEWAY.md)
- [HANNAH Robot OS security](./docs/HANNAH_ROBOT_OS_SECURITY.md) and [HANNAH OS security architecture](./hannah-os/HANNAH_OS_SECURITY_ARCHITECTURE.md)
- [Known issues](./docs/architecture/KNOWN_ISSUES.md)

Every pull request runs a secret scan, dependency audits with recorded exceptions ([`.audit-exceptions.json`](./.audit-exceptions.json)), a licence check and a software bill of materials (CycloneDX); see [`.github/workflows/build.yml`](./.github/workflows/build.yml).
