## What and why

<!-- What changed, and the problem it solves. Link the issue: "Fixes #123". -->

## How it was tested

<!-- The exact commands you ran and their results. Say what you could not run (a real phone, robot, Gazebo, ROS 2, Docker …). -->

## Checklist

- [ ] One focused change; no unrelated reformatting.
- [ ] Tests added or updated for the behaviour change, and the area's tests pass (see CONTRIBUTING.md).
- [ ] New tools and actions go through `SafetyGuard.screen`, and through `SafetyGuard.confirm` if they change anything. No bypass of the Guardian, approvals or the robot Safety Gateway.
- [ ] No secrets, `.env` files, keys, chat text or personal data in code, logs, tests or screenshots.
- [ ] Docs, `.env.example` files and `docs/CHANGELOG.md` (Unreleased) updated where behaviour, configuration or commands changed.
- [ ] New dependencies are justified, have a compatible licence and no unresolved high or critical advisory.
