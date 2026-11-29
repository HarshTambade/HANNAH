# ADR 0007: Privileged operation broker

- Status: Accepted (2026-11-29)

## Context

HANNAH's agents act on the machine. A raw shell or sudo for an agent turns
every prompt injection into a root compromise.

## Decision

- Agents never get a shell. Privileged work goes through `hannah-broker`
  (`hannah-os/platform`), a system service on a Unix socket that identifies
  the caller from the kernel (SO_PEERCRED).
- Only **allowlisted actions** with strictly validated parameters exist; each has a risk class.
- **polkit** (`org.hannah.os.policy`) authorizes the privileged, hardware and
  destructive classes, so a person approves through the desktop's polkit agent
  (or an admin-group rule on headless editions). Safety-critical motion is always refused.
- Every request and decision goes to a hash-chained **audit** log.
- Every image installs the broker unit, the polkit policy, and the sysusers and tmpfiles files from the platform package.

## Consequences

- Each new capability needs an action definition, a policy and tests.
- Headless editions need polkit rules for the admin group instead of an interactive agent.

## Alternatives

- sudoers rules per command: coarse, no parameter validation, no audit chain.
- Agents in a privileged container: the blast radius is the container's privileges.
