# Contributing to HANNAH

Thanks for helping. HANNAH is a companion that can act on people's devices, so the bar is: small, tested changes that keep every safety promise intact.

- **Security issues:** don't open an issue; follow [SECURITY.md](./SECURITY.md).
- **Behaviour:** this project follows the [Code of Conduct](./CODE_OF_CONDUCT.md).
- **Where to start:** [`docs/GOOD_FIRST_ISSUE.md`](./docs/GOOD_FIRST_ISSUE.md) and issues labelled `good first issue`.

## Licence of contributions

HANNAH is **source-available, not open source**: it is released under the [HANNAH Source-Available Non-Commercial License 2.0](./LICENSE). Unless a separate agreement says otherwise, a contribution you submit is provided under that licence and you confirm you have the right to submit it (section 6 of the licence). You keep the copyright in your contribution. Don't submit code you can't license this way, such as code copied from a project with an incompatible licence or generated output you have no rights to.

## The rules that don't bend

1. **No monetisation.** No paid tiers, paywalls, ads, tracking or upsells.
2. **Nothing runs unchecked.** Every new tool goes through `SafetyGuard.screen`, and anything that changes a device, data, a message or the physical world also goes through `SafetyGuard.confirm` (the person's approval). Never add a bypass; the nightly workflow checks for one.
3. **Robots and machines:** motion only through the Safety Gateway, never around it. See [`docs/robotics/SAFETY_GATEWAY.md`](./docs/robotics/SAFETY_GATEWAY.md).
4. **Privacy:** logs and error reports describe operations, never conversations. No chat text, keys or file contents in logs.
5. **No secrets in the client.** Provider keys never go into `VITE_*` variables or committed files.
6. **Honest claims.** Don't present sample data as real, and say what wasn't tested (for example "not run on a physical robot") in the pull request and the docs.

## Set up

You need Node.js 20 or newer (CI uses 24) and npm. Python 3.12 is needed only for the Python parts (fallback service, robotics runtime, HANNAH OS, Robot OS).

```bash
git clone https://github.com/HarshTambade/HANNAH.git
cd HANNAH
npm install
npm install --prefix client --ignore-scripts
npm install --prefix server
cp server/.env.example server/.env    # see "Configuration" in README.md
npm run dev                           # server on :3001, client on :5173
```

The full guide, including mobile, desktop, Docker and Vercel, is in the [README](./README.md#installation-and-setup-detailed).

## Where things live

| Folder | What it is |
| --- | --- |
| `client/` | The app: React + Vite web app, also packaged with Capacitor for Android, iOS and Electron |
| `server/` | The Express API (agents, providers, accounts, workflows, chat apps, robots, devices) |
| `shared/` | Catalogs used by both the client and the server |
| `e2e/` | Playwright browser tests |
| `backend/` | Optional Python (FastAPI) model-step fallback |
| `robotics/` | Robot runtime, simulator profiles, scenarios, ROS 2 and Gazebo |
| `robot-os/`, `hannah-os/` | HANNAH Robot OS and HANNAH OS (images, system services, device hub) |
| `email-security/` | Email security service |
| `cli/`, `sdk/` | Command-line tool and the JavaScript SDK |
| `docs/` | Documentation; the changelog is [`docs/CHANGELOG.md`](./docs/CHANGELOG.md) |

## Test what you change

Run the checks for every area you touched. These are the same commands CI runs ([`.github/workflows/`](./.github/workflows/)).

| Area | Commands |
| --- | --- |
| Client | `npm run lint --prefix client`, `(cd client && npx tsc --noEmit -p .)`, `npm test --prefix client` |
| Server | `npm run lint --prefix server`, `npm test --prefix server` |
| Browser end to end | `npm run build --prefix client`, then `npm run test:e2e --prefix client` (it runs against the built `client/dist`) |
| Python fallback | `python -m pip install -r backend/requirements-test.txt`, then `python -m pytest -q backend/tests` |
| Robot runtime | `cd robotics/runtime && python -m unittest discover -s tests -t .` |
| HANNAH OS services | `cd hannah-os/platform && python -m pip install cryptography && python -m pytest -q tests` |
| Device hub | `cd hannah-os/runtime && python -m unittest discover -s tests -t .` |
| Robot OS | `PYTHONPATH=robot-os/src python -m pytest robot-os/tests/unit -q` |
| Email security | `cd email-security && pip install -e ".[test]" && pytest` |
| CLI | `npm test --prefix cli` |
| Secrets | `node scripts/scan-secrets.mjs` |

Some things can't run on every machine (Gazebo, ROS 2, Docker, real phones, real robots). Say in the pull request what you ran and what you couldn't.

## Pull requests

1. Fork, then branch from `main` (`git checkout -b fix/short-description`).
2. Keep a pull request to one change. Don't reformat or rename code you aren't changing.
3. Add or update tests for any behaviour change. A bug fix comes with a test that fails without it.
4. Update the docs, the `.env.example` files and [`docs/CHANGELOG.md`](./docs/CHANGELOG.md) (under **Unreleased**) when behaviour, configuration or commands change.
5. Write commit messages in the style already used in the history: `type(scope): what changed`, for example `fix(server): refuse a webhook without a signature`. Types: `feat`, `fix`, `docs`, `test`, `ci`, `refactor`, `perf`, `chore`.
6. Run `git diff --check` and the tests above, then fill in the pull request template.

Dependency updates come from Dependabot and must keep CI green. A new dependency needs a reason in the pull request, a compatible licence (CI runs [`scripts/check-licenses.mjs`](./scripts/check-licenses.mjs)) and no unresolved high or critical advisory ([`scripts/audit-gate.mjs`](./scripts/audit-gate.mjs)).

## Never commit

`.env` files, API keys or tokens, downloaded models, build output (`dist/`, `client/electron/`), test output (`test-results/`, `playwright-report/`) or generated native web assets. [`.gitignore`](./.gitignore) covers most of these; CI's secret scan catches the rest.
