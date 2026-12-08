# Claude Code local launcher

## 2026-12-08

Model: GPT-6.2 (thinking configuration not exposed).

Starting revision: `d0eebd0f4f33`. User wants the host-side local-ai recipe
to configure Claude Code against an existing infer-stack alias in the aivm
guest, without manual exports, and switch models by regenerating a private
`claude-local.sh`. Paul reported productive Claude Code sessions against
local models; this provides the same-model harness comparison without a new
serving component.

Extract the existing Pi read-only host connection helpers, guarded probes and
gateway metadata queries into `harnesses/common/`. Reuse them without importing
Pi policy in Claude setup. No runtime/catalog/aivm changes, no new dependencies.
The actual guest helper is shipped over the existing SSH connection. The
private executable launcher contains the selected bearer key, endpoint root,
model/tier aliases, client limits and independent config root. One atomic
replacement updates model and key together. Keep explicit leases external,
make missing optional token-count support advisory, and leave thinking/auto-mode
permission decisions to Claude Code. Do not introduce output restrictions
beyond the advertised model completion ceiling or an explicit operator value.

The full test suite exposed a pre-existing order-dependent failure on the
untouched baseline: `guest_probe.inspect_guest` shallow-copied preferences and
mutated nested compaction overrides in the caller's baseline. A deep copy fixes
that and the existing test now checks the input dictionary is unchanged.
No change to the Pi policy is intended.

Tests use actual generated shell scripts with a fake Claude executable,
serialized SSH helper subprocesses, a local mock token-count HTTP endpoint,
and the original Pi settings/diagnostic tests. No real gateway or aivm instance
is reachable from this editing environment. Client install, native Messages
streaming and actual runtime interpretation of settings remain to be checked
on the user's VM.
