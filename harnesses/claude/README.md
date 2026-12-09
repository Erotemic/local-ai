# Claude Code with local infer-stack models

Run the setup on the host that owns the existing aivm VM and infer-stack
configuration. The guest does not need a local-ai checkout or infer-stack
installation. Setup shares connection discovery and existing SSH access with
the [Pi recipe](../pi/README.md), but has its own launcher and never reads or
writes Pi settings.

## Quick start and switching models

On the host, acquire your desired endpoint with infer-stack as usual. Setup
borrows an already-served model alias; it does not acquire a lease, restart a
server, start a VM, or change firewall rules. List currently available aliases:

```bash
cd ~/code/local-ai
./harnesses/claude/setup.sh --list-models
```

Select the exact alias (not merely the underlying model name). For example,
if this endpoint is present:

```bash
./harnesses/claude/setup.sh --model qwen4-35b-a3b-unsloth-iq4-xs-196k-f16-eager
```

The active VM is selected automatically, or the sole VM if only one is
configured. Use `--vm NAME` to select a different VM. The host queries
infer-stack and writes an executable `~/.local/bin/claude-local.sh` in the
selected guest. No environment-variable setup or additional checkout is needed
inside the guest. If Claude Code is missing, setup uses the official native
Linux installer; the VM needs access to its download servers. Existing
installations are reused without upgrading them. Use `--no-install` to require
an existing installation. Use `--dry-run` to inspect the plan without writing
anything or invoking the installer; `--json` shows the full redacted report.

In the VM, in whichever project you want to work on:

```bash
cd ~/code/shufflemath
claude-local.sh
```

If `~/.local/bin` is not on your PATH, use `~/.local/bin/claude-local.sh`. The
launcher forwards arguments unchanged, preserves the working directory, and
works with the usual Claude Code flags (`-p`, `--resume`, etc.). It supplies
`--settings '{"showThinkingSummaries":true,"verbose":true}'` and
`--thinking-display summarized` by default. The latter requests visible
thinking from the API; the settings enable its display in the terminal.
Although the API calls this mode "summarized", the local gateway can return
raw model reasoning in its thinking blocks. The launcher does not summarize
that text itself. The completeness of what you see depends on the model,
gateway translation and Claude Code renderer. The display flag was verified
with Claude Code 2.1.339; older client releases may not support it.
An explicit `--settings` or `--thinking-display` independently replaces the
corresponding default. For example, `claude-local.sh --thinking-display omitted`
requests no visible thinking text. The launcher does not write settings files
or change the model's reasoning budget.
Execute it; do not source it. No shell startup files are modified.

To switch models, run the same setup command on the **host** with a different
served alias, then start a new Claude Code session in the VM. For example, if
Inkling is served:

```bash
./harnesses/claude/setup.sh --model inkling-2-mini-maya-long
```

The launcher is replaced atomically (or left untouched if identical). It
refuses to overwrite an unrelated handwritten file or symlink with the same
name. The old key is not kept in a backup. Existing sessions keep the model
and environment with which they were launched; restart them to switch. Do
not release a lease still required by a running session. Rerun setup after
rotating a gateway key, changing endpoint metadata, or changing VM networking.

## Source of each setting

The host queries the installed infer-stack `env OPENAI_BASE_URL`,
`env LITELLM_PORT` and `env LITELLM_MASTER_KEY` commands. Ordinary setup and
`--list-models` invoke the installed CLI directly, including its own Python
environment and entry point. Explicit `--dry-run` retains the stricter
read-only guard shared with the Pi doctor. Authenticated `/v1/models` verifies the alias, and
`/model/info` (or `/v1/model/info`) provides the advertised route limits.
No inference catalog or secret file format is copied into local-ai.
The same shared aivm helper selects the VM, inspects its configured and live
network, resolves the gateway root, and checks existing SSH access. A local
loopback/wildcard address is replaced with the VM-reachable bridge address.
Nonlocal pinned URLs and their path prefixes are retained. A trailing `/v1`
is removed because Claude Code adds `/v1/messages` itself.

| Launcher variable | Source or policy |
| --- | --- |
| `ANTHROPIC_BASE_URL` | Verified VM-reachable infer-stack gateway root |
| `ANTHROPIC_AUTH_TOKEN` | infer-stack gateway key, bearer authentication |
| `ANTHROPIC_MODEL` | `--model` exact served alias |
| `ANTHROPIC_DEFAULT_{FABLE,OPUS,SONNET,HAIKU}_MODEL` | Same alias by default; optional explicit tier mappings |
| `ANTHROPIC_CUSTOM_MODEL_OPTION` | Selected alias for the model picker |
| `CLAUDE_CODE_MAX_CONTEXT_TOKENS` | Smallest advertised context across selected aliases |
| `CLAUDE_CODE_MAX_OUTPUT_TOKENS` | Smallest advertised output ceiling (when available) |
| `CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS` | `--subagents`, default 1 |
| `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` | 1 |
| `CLAUDE_CODE_DISABLE_1M_CONTEXT` | 1 |
| `CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST` | 1, for client releases supporting host-owned provider selection |
| `CLAUDE_CONFIG_DIR` | Guest `~/.claude-local` |

Unknown context metadata requires an explicit `--context-tokens` value instead
of guessing from the model name. Unknown completion metadata is reported;
when some selected aliases advertise an output limit, the smallest known
limit is used, and the other routes remain unverified. If no alias advertises
one, the launcher leaves the client's output default. Both limits can be
explicitly overridden (`--context-tokens`, `--max-output-tokens`) without
exceeding a known advertised ceiling. These settings communicate capacity to
the client, not new server-side limits or a treatment for thinking loops.
Do not infer a model's supported Anthropic effort/thinking settings merely
from its OpenAI reasoning metadata. The recipe does not impose a reasoning
budget or permission mode. It deliberately does not disable the auto-mode
server safety checks or choose a special auto-mode classifier. Use the
client's own permissions and effort controls as appropriate.

For a controlled comparison of agent harnesses, leave every tier on the same
model. For a mixed-model arrangement, override just the desired tier aliases:

```bash
./harnesses/claude/setup.sh \
  --model qwen4-35b-a3b-unsloth-iq4-xs-196k-f16-eager \
  --haiku-model inkling-2-mini-maya-long \
  --sonnet-model inkling-2-mini-maya-long
```

`--opus-model` and `--fable-model` are also available. Every selected alias
must be served by the gateway. The client context override and output ceiling
apply globally, so use the smallest appropriate budget when mixing models
with different capacities. Increase `--subagents` explicitly when your
endpoint has capacity for parallel requests.

See the current upstream [Claude Code environment variable reference](https://code.claude.com/docs/en/env-vars),
[model configuration](https://code.claude.com/docs/en/model-config), and
[LLM gateway documentation](https://code.claude.com/docs/en/llm-gateway).
These settings depend on the installed client version; they are not proof
that every version honors the same override rules.

## Privacy and protocol checks

The gateway key is transferred via SSH stdin and stored **in the private
mode-0700 guest launcher**. It is not printed, included in a command line,
committed to Git, or copied to Pi settings. This deliberately gives the
selected agent user access to the gateway credential, just as other trusted
local API clients require. The key is still available to that user, root,
and processes running with sufficient access; it is not a secret broker or a
VM security boundary. Use a trusted guest and do not share the launcher. On
a private HTTP VM bridge, authentication is not TLS encrypted; use an
appropriately trusted network. Recreate the launcher when credentials rotate.

The separate `~/.claude-local` config directory retains local session history,
settings, and plugins across model switches while leaving normal `~/.claude`
alone. The launcher clears conflicting inherited provider/authentication and
thinking-limit variables. The host-owned provider setting is intended to
avoid settings-file routing overrides on clients that support it. This is not
an egress sandbox: existing project hooks, explicit user flags, external tools
or client-version-specific behavior can still affect requests. Inspect the
actual server logs before using sensitive code in an unfamiliar gateway.

Guest model discovery is required; the native Anthropic
`/v1/messages/count_tokens` probe is advisory and requests no completion.
A usable gateway may omit that route. Neither model listing nor token counting
proves streamed reasoning/tool-call compatibility. For the first real test in
the guest, run:

```bash
claude-local.sh -p --allowedTools Bash --output-format stream-json --verbose \
  'Use Bash to execute printf "LOCAL_TOOL_OK\\n" and report the observed result.'
```

Confirm the selected alias in infer-stack/LiteLLM logs. If the model returns
HTTP errors or cannot issue tools, inspect the gateway's Anthropic Messages
translation rather than changing model aliases or starting a second serving
stack. The launcher only configures an existing route; no protocol proxy or
new serving runtime is installed by local-ai.

Use `--ssh-target`, `--aivm-config`, `--aivm-python`, `--infer-stack-python`,
or `--timeout` for the same connection overrides as the Pi recipe. If
connection discovery fails, run setup with `--dry-run --json` to inspect the
sanitized diagnostics. If an ordinary setup fails during `infer-stack env`,
its report distinguishes command failure, empty output and extra output lines.
Verify the public queries directly without printing the credential:

```bash
infer-stack env OPENAI_BASE_URL
if infer-stack env LITELLM_MASTER_KEY >/dev/null; then
    echo "Master key query succeeded"
else
    echo "Master key query failed"
fi
```

If both direct queries fail, resolve the installed infer-stack configuration
or executable first. No network/firewall repair is attempted automatically.

## Implementation boundary

`harnesses/common/connection.py` holds shared host connection and CLI
query mechanics; `gateway.py` contains the small standard-library gateway
queries used on both host and guest. `aivm_probe.py` and `stack_probe.py` are the
original guarded probes moved here for reuse. `guest_source` embeds the
shared gateway code over SSH, avoiding an extra installed Python package or
repository mount. Each harness owns its own policy and configuration writer.
Pi and Claude do not import one another. This recipe requires no changes to
infer-stack or aivm and adds no runtime dependencies to serving.

Run `python -m pytest -q tests` on the host checkout to test the recipes with
mocked endpoint and VM discovery plus executable launcher fixtures. Real
Claude Code and live VM/gateway behavior require the smoke test above.
