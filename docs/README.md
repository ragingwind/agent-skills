# Verification and implementation runbooks

This directory holds historical implementation and verification runbooks for
Agent Foreman features. Each runbook records the scope, probes, and checks
from the commit it was written at; for current installation and workflow
documentation, see the [Agent Foreman README](../plugins/agent-foreman/README.md)
and [ARCHITECTURE.md](../plugins/agent-foreman/ARCHITECTURE.md).

## Runbooks

- [antigravity-foreman.md](antigravity-foreman.md): Native Antigravity CLI
  plugin packaging, launcher installation, and discovery verification.
- [codex-foreman.md](codex-foreman.md): Running Agent Foreman as a Codex
  session, including check timers and queue alerts.
- [remove-default-kit.md](remove-default-kit.md): Removing the bundled default
  kit skills and moving evidence requirements onto loop steps.
- [terminal-backends.md](terminal-backends.md): Adding Rex alongside Herdr as
  an interactive terminal backend and verifying journal-based turn waiting.
