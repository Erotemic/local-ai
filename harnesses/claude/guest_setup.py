"""Install or switch a private Claude Code launcher in an existing VM.

Shipped through SSH with common.gateway. Standard library only; no checkout
or infer-stack installation is needed in the VM.
"""
import json
import os
from pathlib import Path
import shlex
import re
import shutil
import stat
import subprocess
import sys
import tempfile

if '__file__' in globals():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common.gateway import count_tokens, default_routes, models

MARKER = b'#!/usr/bin/env bash\n# Managed by local-ai/harnesses/claude.\n'
TIERS = ('FABLE', 'OPUS', 'SONNET', 'HAIKU')
DEFAULT_SETTINGS = {'showThinkingSummaries': True, 'verbose': True}
# Do not inherit stale provider selection, authentication or budget settings.
CLEAR = (
    'ANTHROPIC_API_KEY', 'CLAUDE_CODE_OAUTH_TOKEN', 'ANTHROPIC_CUSTOM_HEADERS',
    'ANTHROPIC_SMALL_FAST_MODEL', 'ANTHROPIC_PROFILE', 'ANTHROPIC_ORGANIZATION_ID',
    'ANTHROPIC_FEDERATION_RULE_ID', 'ANTHROPIC_WORKSPACE_ID',
    'CLAUDE_CODE_USE_BEDROCK', 'CLAUDE_CODE_USE_BEDROCK_MANTLE', 'CLAUDE_CODE_USE_MANTLE', 'CLAUDE_CODE_USE_VERTEX',
    'CLAUDE_CODE_USE_FOUNDRY', 'CLAUDE_CODE_USE_AWS', 'CLAUDE_CODE_USE_GOOGLE_CLOUD',
    'CLAUDE_CODE_MAX_OUTPUT_TOKENS', 'MAX_THINKING_TOKENS', 'CLAUDE_CODE_EFFORT_LEVEL',
    'CLAUDE_CODE_AUTO_MODE_MODEL', 'CLAUDE_CODE_AUTO_MODE_SERVER',
)


def public_environment(payload, home):
    model = payload['model']
    env = {
        'ANTHROPIC_BASE_URL': payload['url'],
        'ANTHROPIC_MODEL': model,
        'ANTHROPIC_CUSTOM_MODEL_OPTION': model,
        **{'ANTHROPIC_DEFAULT_' + tier + '_MODEL': payload['tiers'][tier] for tier in TIERS},
        'CLAUDE_CONFIG_DIR': str(home / '.claude-local'),
        'CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST': '1',
        'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1',
        'CLAUDE_CODE_DISABLE_1M_CONTEXT': '1',
        'CLAUDE_CODE_MAX_CONTEXT_TOKENS': str(payload['context_tokens']),
        'CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS': str(payload['subagents']),
    }
    if payload.get('output_tokens') is not None:
        env['CLAUDE_CODE_MAX_OUTPUT_TOKENS'] = str(payload['output_tokens'])
    # Do not assert reasoning/effort support merely because the gateway says
    # an OpenAI route supports it. Anthropic protocol translation is separate.
    return env


def render_launcher(payload, home, executable):
    env = {**public_environment(payload, home), 'ANTHROPIC_AUTH_TOKEN': payload['key']}
    lines = [MARKER.decode().rstrip('\n'),
             '# Private: contains the gateway bearer token. Regenerate on the host to switch models.',
             'set +x',
             'if [[ "${BASH_SOURCE[0]}" != "$0" ]]; then',
             '    printf "%s\\n" "Execute claude-local.sh; do not source it." >&2',
             '    return 1',
             'fi',
             'set -eu', 'umask 077',
             'unset ' + ' '.join(CLEAR)]
    lines += ['export ' + name + '=' + shlex.quote(value) for name, value in env.items()]
    # Never change cwd, and forward ordinary CLI flags, prompts and --resume.
    # All values, including the token and executable path, are shell-quoted.
    # Request visible reasoning from the API as well as displaying it in
    # the terminal. Explicit CLI options override each default independently.
    # Do not edit the user's settings files or change thinking budgets.
    settings = shlex.quote(json.dumps(DEFAULT_SETTINGS, separators=(',', ':')))
    lines += ['mkdir -p -- "$CLAUDE_CONFIG_DIR"',
              'defaults=(--settings ' + settings + ')',
              'thinking_defaults=(--thinking-display summarized)',
              'for arg in "$@"; do',
              '    case "$arg" in',
              '        --) break ;;',
              '        --settings|--settings=*) defaults=() ;;',
              '        --thinking-display|--thinking-display=*) thinking_defaults=() ;;',
              '    esac',
              'done',
              'exec ' + shlex.quote(str(executable)) + ' "${defaults[@]}" "${thinking_defaults[@]}" "$@"', '']
    return '\n'.join(lines).encode()


def find_claude(home):
    local = home / '.local/bin/claude'
    if local.is_file() and os.access(local, os.X_OK):
        return str(local)
    return shutil.which('claude')


def version(executable, timeout):
    # Verify the binary without using the inference credential. Never forward
    # raw output from installation or launcher failure into a shareable report.
    result = subprocess.run([executable, '--version'], stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError('Claude Code --version failed; inspect installation in the guest.')
    match = re.search(r'\b\d+\.\d+\.\d+(?:[-+][a-zA-Z0-9.-]+)?\b', result.stdout)
    return match.group(0) if match else None


def install_claude(timeout):
    """Official native installer, used only when Claude Code is missing."""
    # Download to a temporary private file, rather than piping a partial
    # download to a shell. Never send the gateway key to the installer.
    with tempfile.TemporaryDirectory(prefix='local-ai-claude-') as tmp:
        script = str(Path(tmp) / 'install.sh')
        for command in (['curl', '--fail', '--silent', '--show-error', '--location',
                         '--proto', '=https', '--proto-redir', '=https', '--output', script,
                         'https://claude.ai/install.sh'], ['bash', script]):
            result = subprocess.run(command, stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=timeout)
            if result.returncode:
                raise RuntimeError('Claude Code installation failed (' + command[0] + ').')


def check_destination(path):
    """Never overwrite a handwritten launcher or follow a launcher symlink."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        raise RuntimeError('Launcher path is not an owned regular file; refusing to replace it.')
    with path.open('rb') as stream:
        if stream.read(len(MARKER)) != MARKER:
            raise RuntimeError('Launcher is not managed by local-ai; move it aside before setup.')
    return path.read_bytes()


def install_launcher(path, content):
    old = check_destination(path)
    if old == content and stat.S_IMODE(path.stat().st_mode) == 0o700:
        return 'unchanged'
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.claude-local-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            os.fchmod(stream.fileno(), 0o700)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        # No backup containing a stale master key; the old complete launcher
        # remains in place until the single atomic replacement succeeds.
        if check_destination(path) != old:
            raise RuntimeError('Launcher changed during setup; retry.')
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return 'created' if old is None else 'updated'


def apply(payload, home=None):
    home = Path.home() if home is None else Path(home)
    path = home / '.local/bin/claude-local.sh'
    report = {'status': 'blocked', 'launcher': str(path), 'warnings': [],
              'environment': public_environment(payload, home), 'dry_run': payload['dry_run']}
    try:
        check_destination(path)
        # Use the same addressing check as the Pi recipe, independent of any
        # existing Pi settings, credential files, packages or installations.
        routes = default_routes()
        gateway = payload.get('connection_gateway')
        if routes and gateway and gateway not in [r['gateway'] for r in routes if r['metric'] == routes[0]['metric']]:
            raise RuntimeError('Guest default route disagrees with the selected VM network.')
        probe = models(payload['url'], payload['key'], payload['timeout'])
        report['guest_models'] = probe
        required = {payload['model'], *payload['tiers'].values()}
        if probe['status'] != 'ok' or not required <= set(probe.get('models', [])):
            raise RuntimeError('Selected models are not discoverable through the guest gateway; acquire them or repair connectivity.')
        # Token counting is advisory: some usable Messages gateways omit it.
        report['anthropic_count_tokens'] = count_tokens(payload['url'], payload['key'], payload['timeout'], payload['model'])
        if report['anthropic_count_tokens']['status'] != 'ok':
            report['warnings'].append('Anthropic token-count endpoint not verified; test a Claude Code tool call after setup.')
        executable = find_claude(home)
        report['claude_path'] = executable
        report['will_install_claude'] = executable is None and payload['install']
        if not executable and not payload['install']:
            raise RuntimeError('Claude Code is not installed; rerun without --no-install.')
        if payload['dry_run']:
            report['status'] = 'ok'
            return report
        if executable is None:
            install_claude(payload['install_timeout'])
            executable = find_claude(home)
            if executable is None:
                raise RuntimeError('Installer finished but Claude Code was not found in the guest.')
        report['claude_path'] = executable
        report['claude_version'] = version(executable, payload['timeout'])
        report['change'] = install_launcher(path, render_launcher(payload, home, executable))
        report['status'] = 'ok'
    except RuntimeError as exc:
        report['error'] = str(exc)  # Only fixed local diagnostic messages.
    except Exception as exc:
        report['error'] = type(exc).__name__  # Do not print arbitrary output/credentials.
    return report


if __name__ == '__main__':
    try:
        result = apply(json.load(sys.stdin))
        print(json.dumps(result))
        sys.exit(0 if result['status'] == 'ok' else 1)
    except Exception as exc:
        print(json.dumps({'status': 'blocked', 'error': type(exc).__name__}))
        sys.exit(1)
