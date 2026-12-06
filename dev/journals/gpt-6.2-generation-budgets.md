# Generation budget configuration

## 2026-12-06 13:48:38 -0500

Model: ChatGPT GPT-6.2 (thinking configuration not exposed).

The user wants to tune Qwen4's generation ceiling and context headroom without
changing the behavior of Inkling or every other model. The controlled gateway
metadata experiment changed Pi's advertised max-out from 16.4K to 32.8K for
Qwen4 alone. Qwen4 declares none/low/high/xhigh, so do not invent medium support.

Use Pi's documented modelOverrides map and exact provider/model key; keep
existing global compaction settings, other entries and credentials untouched.
Allow concrete Pi effort values, distinguishing interactive adaptive aliases
from saved native levels. Report advertised limits (not tested runtime caps),
and warn about headroom. This fits the existing doctor/setup workflow instead
of adding another configuration writer. The existing startup/subagent effort
policy remains; closing the live Pi process before setup remains important.

Validation: 47 targeted Pi doctor/setup/budget tests passed with mocked
remote commands and gateway responses. The real Pi 1.5.2 process and project
settings are not available here. Check the installed release's per-model
compaction setting support and live behavior on namek/aivm before drawing
conclusions about GLLA reliability.
