"""Host selection and private guest launcher; no model, network or VM required."""
import json
import os
from pathlib import Path
import shlex
import stat
import subprocess
import sys
from unittest.mock import patch

import pytest

HARNESS = Path(__file__).resolve().parents[1] / 'harnesses'
sys.path.insert(0, str(HARNESS))
from claude import guest_setup as guest
from claude import setup as host
from common import connection, gateway

MODEL = 'qwen4-35b-a3b-unsloth-iq4-xs-196k-f16-eager'
SMALL = 'inkling-2-mini-maya-long'
# Shell metacharacters deliberately included to test literal quoting.
KEY = "TEST-PRIVATE-'$(touch DO-NOT-CREATE)'"
URL = 'http://10.77.0.1:14042'


def payload(**changes):
    return dict(url=URL, key=KEY, model=MODEL,
                tiers={tier: MODEL for tier in guest.TIERS},
                context_tokens=196608, output_tokens=32768, subagents=1,
                connection_gateway='10.77.0.1', timeout=2, install_timeout=30,
                install=True, dry_run=False) | changes


@pytest.fixture
def guest_probe(monkeypatch):
    monkeypatch.setattr(guest, 'default_routes', lambda: [{'gateway': '10.77.0.1', 'metric': 100}])
    monkeypatch.setattr(guest, 'models', lambda *args: {'status': 'ok', 'models': [MODEL, SMALL]})
    monkeypatch.setattr(guest, 'count_tokens', lambda *args: {'status': 'ok', 'input_tokens': 4})


def fake_claude(home):
    exe = home / '.local/bin/claude'
    exe.parent.mkdir(parents=True)
    exe.write_text('#!' + sys.executable + '\n'
                   'import json,os,sys\n'
                   'if sys.argv[1:]==["--version"]:\n'
                   ' print("2.1.300 (Claude Code)")\n'
                   'else:\n'
                   ' print(json.dumps({"args":sys.argv[1:], "cwd":os.getcwd(), "env":dict(os.environ)}))\n')
    exe.chmod(0o700)
    return exe


def launch(script, cwd):
    env = dict(os.environ, ANTHROPIC_API_KEY='old-cloud-key',
               CLAUDE_CODE_USE_VERTEX='1', ANTHROPIC_MODEL='old-model',
               MAX_THINKING_TOKENS='512', CLAUDE_CODE_MAX_OUTPUT_TOKENS='111',
               ANTHROPIC_AUTH_TOKEN='wrong-token', CLAUDE_CONFIG_DIR='/unused')
    proc = subprocess.run([str(script), '--resume', 'session with spaces', '-p', 'read theorem'],
                          cwd=cwd, env=env, check=True, capture_output=True, text=True)
    return json.loads(proc.stdout)


def test_installed_launcher_passes_exact_model_limits_and_arguments(tmp_path, guest_probe):
    fake_claude(tmp_path)
    previous = tmp_path / '.claude'
    previous.mkdir()
    (previous / 'settings.json').write_text('{"preserve":true}')
    pi = tmp_path / '.pi/agent'
    pi.mkdir(parents=True)
    (pi / 'settings.json').write_text('{"unchanged":true}')
    result = guest.apply(payload(), tmp_path)
    assert result['status'] == 'ok', result
    assert result['change'] == 'created' and result['claude_version'] == '2.1.300'
    assert KEY not in json.dumps(result)
    script = Path(result['launcher'])
    assert script == tmp_path / '.local/bin/claude-local.sh'
    assert stat.S_IMODE(script.stat().st_mode) == 0o700
    assert not (tmp_path / '.claude-local').exists()
    assert subprocess.run(['bash', '-n', str(script)], capture_output=True).returncode == 0
    info = launch(script, tmp_path)
    env = info['env']
    assert env['ANTHROPIC_AUTH_TOKEN'] == KEY
    assert env['ANTHROPIC_BASE_URL'] == URL
    assert env['ANTHROPIC_MODEL'] == MODEL
    for tier in guest.TIERS:
        assert env['ANTHROPIC_DEFAULT_' + tier + '_MODEL'] == MODEL
    assert env['CLAUDE_CODE_MAX_CONTEXT_TOKENS'] == '196608'
    assert env['CLAUDE_CODE_MAX_OUTPUT_TOKENS'] == '32768'
    assert env['CLAUDE_CONFIG_DIR'] == str(tmp_path / '.claude-local')
    assert env['CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS'] == '1'
    assert env['CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC'] == '1'
    for stale in ('ANTHROPIC_API_KEY', 'CLAUDE_CODE_USE_VERTEX', 'MAX_THINKING_TOKENS'):
        assert stale not in env
    assert info['cwd'] == str(tmp_path)
    assert info['args'][0] == '--settings'
    assert json.loads(info['args'][1]) == {'showThinkingSummaries': True, 'verbose': True}
    assert info['args'][2:4] == ['--thinking-display', 'summarized']
    assert info['args'][4:] == ['--resume', 'session with spaces', '-p', 'read theorem']
    assert not (tmp_path / 'DO-NOT-CREATE').exists()
    assert (previous / 'settings.json').read_text() == '{"preserve":true}'
    assert (pi / 'settings.json').read_text() == '{"unchanged":true}'



@pytest.mark.parametrize('args, inject_settings, inject_thinking', [
    ([], True, True),
    (['--settings', '{"verbose":false}', '-p', 'hello'], False, True),
    (['--settings=/tmp/settings with spaces.json', '-p', 'hello'], False, True),
    (['--thinking-display', 'omitted', '-p', 'hello'], True, False),
    (['--thinking-display=omitted', '-p', 'hello'], True, False),
    (['--settings', '{"verbose":false}', '--thinking-display=omitted'], False, False),
    (['--thinking-display', 'omitted', '--settings=/tmp/settings.json'], False, False),
    (['--', '--settings', '--thinking-display'], True, True),
])
def test_launcher_display_defaults_and_explicit_override(
        tmp_path, guest_probe, args, inject_settings, inject_thinking):
    fake_claude(tmp_path)
    result = guest.apply(payload(), tmp_path)
    assert result['status'] == 'ok'
    proc = subprocess.run([result['launcher'], *args], cwd=tmp_path,
                          check=True, capture_output=True, text=True)
    actual = json.loads(proc.stdout)['args']
    if inject_settings:
        assert actual[0] == '--settings'
        assert json.loads(actual[1]) == {'showThinkingSummaries': True, 'verbose': True}
        actual = actual[2:]
    if inject_thinking:
        assert actual[:2] == ['--thinking-display', 'summarized']
        actual = actual[2:]
    assert actual == args
    assert not (tmp_path / '.claude-local/settings.json').exists()


def test_model_switch_replaces_only_managed_script_and_preserves_local_history(tmp_path, guest_probe):
    fake_claude(tmp_path)
    first = guest.apply(payload(), tmp_path)
    script = Path(first['launcher'])
    original = script.read_bytes()
    assert guest.apply(payload(), tmp_path)['change'] == 'unchanged'
    assert script.read_bytes() == original
    local = tmp_path / '.claude-local'
    local.mkdir()
    (local / 'settings.json').write_text('{"history":"keep"}')
    second = guest.apply(payload(model=SMALL, tiers={tier: SMALL for tier in guest.TIERS},
                                 context_tokens=131072, output_tokens=None, key='ROTATED-KEY'), tmp_path)
    assert second['status'] == 'ok' and second['change'] == 'updated'
    env = launch(script, tmp_path)['env']
    assert env['ANTHROPIC_MODEL'] == SMALL and env['ANTHROPIC_AUTH_TOKEN'] == 'ROTATED-KEY'
    assert env['CLAUDE_CODE_MAX_CONTEXT_TOKENS'] == '131072'
    assert 'CLAUDE_CODE_MAX_OUTPUT_TOKENS' not in env
    assert original != script.read_bytes()
    assert 'TEST-PRIVATE' not in script.read_text()
    assert (local / 'settings.json').read_text() == '{"history":"keep"}'
    assert sorted(p.name for p in script.parent.iterdir()) == ['claude', 'claude-local.sh']


def test_dry_run_does_not_install_or_create_directories(tmp_path, guest_probe, monkeypatch):
    monkeypatch.setattr(guest, 'find_claude', lambda home: None)
    with patch.object(guest, 'install_claude') as install, patch.object(guest, 'version') as version:
        result = guest.apply(payload(dry_run=True), tmp_path)
    assert result['status'] == 'ok' and result['will_install_claude']
    assert KEY not in json.dumps(result)
    install.assert_not_called()
    version.assert_not_called()
    assert list(tmp_path.iterdir()) == []


def test_missing_claude_is_installed_once_and_install_failure_preserves_launcher(tmp_path, guest_probe):
    with patch.object(guest, 'find_claude', return_value=None), patch.object(guest, 'install_claude') as install:
        result = guest.apply(payload(install=False), tmp_path)
        assert result['status'] == 'blocked'
        install.assert_not_called()
    # Simulate the native installer with a real executable; no download.
    with patch.object(guest, 'find_claude', side_effect=[None, str(tmp_path / '.local/bin/claude')]), \
         patch.object(guest, 'install_claude', side_effect=lambda _: fake_claude(tmp_path)) as install:
        result = guest.apply(payload(), tmp_path)
    assert result['status'] == 'ok' and result['will_install_claude']
    install.assert_called_once_with(30)
    script = Path(result['launcher'])
    before = script.read_bytes()
    with patch.object(guest, 'find_claude', return_value=None), patch.object(guest, 'install_claude', side_effect=RuntimeError('install failed')):
        assert guest.apply(payload(), tmp_path)['status'] == 'blocked'
    assert script.read_bytes() == before


def test_preflight_rejects_missing_route_or_model_before_install(tmp_path, guest_probe, monkeypatch):
    monkeypatch.setattr(guest, 'models', lambda *a: {'status': 'ok', 'models': [SMALL]})
    with patch.object(guest, 'install_claude') as install:
        result = guest.apply(payload(), tmp_path)
        assert result['status'] == 'blocked' and 'discoverable' in result['error']
        install.assert_not_called()
    monkeypatch.setattr(guest, 'default_routes', lambda: [{'gateway': '10.88.0.1', 'metric': 10}])
    assert 'default route' in guest.apply(payload(), tmp_path)['error']
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize('symlink', [False, True])
def test_never_overwrite_an_unmanaged_launcher(tmp_path, guest_probe, symlink):
    fake_claude(tmp_path)
    path = tmp_path / '.local/bin/claude-local.sh'
    other = tmp_path / 'handwritten'
    other.write_text('my own code\n')
    if symlink:
        path.symlink_to(other)
    else:
        path.write_bytes(other.read_bytes())
    assert guest.apply(payload(), tmp_path)['status'] == 'blocked'
    assert path.read_text() == 'my own code\n'
    assert path.is_symlink() == symlink


def test_token_count_unavailable_is_advisory(tmp_path, guest_probe, monkeypatch):
    fake_claude(tmp_path)
    monkeypatch.setattr(guest, 'count_tokens', lambda *a: {'status': 'HTTP 404'})
    result = guest.apply(payload(), tmp_path)
    assert result['status'] == 'ok'
    assert result['warnings']


@pytest.fixture
def host_probe(monkeypatch):
    def stack(args, report, *, guarded=True):
        assert guarded == args.dry_run
        report['host_gateway'] = {'status': 'ok', 'models': [MODEL, SMALL]}
        return 'http://127.0.0.1:14042/v1', KEY
    def vm(args, report):
        info = {'vm': 'test-vm'}
        report['aivm'] = info
        return info
    def resolve(args, vm, url, report):
        report['connection'] = {'endpoint_preview_safe': True}
        report['connection_gateway'] = '10.77.0.1'
        return connection.desired_url(url, report['connection_gateway'])
    def caps(url, key, timeout, model):
        return {'status': 'ok', 'max_input_tokens': 196608 if model == MODEL else 131072,
                'max_output_tokens': 32768 if model == MODEL else 16384}
    monkeypatch.setattr(connection, 'query_stack', stack)
    monkeypatch.setattr(connection, 'query_aivm', vm)
    monkeypatch.setattr(connection, 'resolve_connection', resolve)
    monkeypatch.setattr(connection, 'ssh_argv', lambda *a: ['ssh', 'vm'])
    monkeypatch.setattr(gateway, 'capabilities', caps)


def test_host_passes_infer_stack_metadata_and_key_over_stdin_only(host_probe):
    with patch.object(connection, 'run', return_value=(0, '{"status":"ok","launcher":"/private/claude-local.sh"}')) as run:
        result = host.configure(host.build_parser().parse_args(['--model', MODEL, '--dry-run']))
    assert result['status'] == 'ok'
    argv, timeout, data = run.call_args.args
    assert KEY not in ' '.join(argv)
    assert KEY not in json.dumps(result)
    p = json.loads(data)
    assert p['key'] == KEY and p['url'] == URL and p['model'] == MODEL
    assert p['context_tokens'] == 196608 and p['output_tokens'] == 32768
    assert all(value == MODEL for value in p['tiers'].values())
    assert p['dry_run'] is True
    assert argv[:2] == ['ssh', 'vm']
    # The shipped code contains actual shared gateway support, not a reference
    # to local-ai or infer-stack being installed in the VM.
    command = shlex.split(argv[-1])
    assert command[:3] == ['python3', '-B', '-c']
    compile(command[3], '<remote>', 'exec')


def test_mixed_tiers_use_conservative_shared_limits(host_probe):
    with patch.object(connection, 'run', return_value=(0, '{"status":"ok"}')) as run:
        args = host.build_parser().parse_args(['--model', MODEL, '--haiku-model', SMALL, '--sonnet-model', SMALL])
        result = host.configure(args)
    p = json.loads(run.call_args.args[2])
    assert result['status'] == 'ok'
    assert p['context_tokens'] == 131072 and p['output_tokens'] == 16384
    assert p['tiers'] == {'FABLE': MODEL, 'OPUS': MODEL, 'SONNET': SMALL, 'HAIKU': SMALL}


def test_model_listing_and_unknown_alias_never_contact_guest(host_probe):
    with patch.object(connection, 'query_aivm') as vm, patch.object(connection, 'run') as run:
        listing = host.configure(host.build_parser().parse_args(['--list-models']))
        assert listing['models'] == sorted([MODEL, SMALL])
        missing = host.configure(host.build_parser().parse_args(['--model', 'not-served']))
        assert missing['status'] == 'blocked' and missing['missing_models'] == ['not-served']
        vm.assert_not_called()
        run.assert_not_called()


def test_missing_metadata_requires_explicit_context_but_not_output(host_probe, monkeypatch):
    monkeypatch.setattr(gateway, 'capabilities', lambda *a: {'status': 'unknown'})
    with patch.object(connection, 'run', return_value=(0, '{"status":"ok"}')) as run:
        result = host.configure(host.build_parser().parse_args(['--model', MODEL]))
        assert result['status'] == 'blocked' and '--context-tokens' in result['error']
        run.assert_not_called()
        result = host.configure(host.build_parser().parse_args(['--model', MODEL, '--context-tokens', '65536']))
        assert result['status'] == 'ok' and result['warnings']
        p = json.loads(run.call_args.args[2])
        assert p['context_tokens'] == 65536 and p['output_tokens'] is None


def test_override_cannot_exceed_known_ceiling(host_probe):
    with patch.object(connection, 'run') as run:
        for option, value in [('--context-tokens', '262144'), ('--max-output-tokens', '65536')]:
            result = host.configure(host.build_parser().parse_args(['--model', MODEL, option, value]))
            assert result['status'] == 'blocked' and 'exceeds' in result['error']
        run.assert_not_called()


def test_remote_source_runs_in_guest_without_checkout(tmp_path):
    # Actual subprocess: no imports from the local-ai repository are available.
    # Blocked launcher path causes an immediate local preflight error before
    # network use. Both main module and embedded shared module must load.
    path = tmp_path / '.local/bin/claude-local.sh'
    path.parent.mkdir(parents=True)
    path.write_text('unmanaged')
    env = dict(os.environ, HOME=str(tmp_path))
    env.pop('PYTHONPATH', None)
    source = connection.guest_source(HARNESS / 'claude/guest_setup.py')
    proc = subprocess.run([sys.executable, '-B', '-c', source], cwd=tmp_path,
                          env=env, input=json.dumps(payload()), capture_output=True, text=True)
    assert proc.returncode == 1
    result = json.loads(proc.stdout)
    assert 'not managed' in result['error']
    assert KEY not in proc.stdout and not proc.stderr


def test_token_count_probe_uses_native_messages_path_and_auth():
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread
    requests = []
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append((self.path, self.headers.get('Authorization'), self.headers.get('anthropic-version'), body))
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"input_tokens":4}')
        def log_message(self, *args):
            pass
    server = HTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = gateway.count_tokens(f'http://127.0.0.1:{server.server_port}/proxy/v1', 'TEST-KEY', 2, MODEL)
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
    assert result == {'status': 'ok', 'input_tokens': 4}
    assert requests == [('/proxy/v1/messages/count_tokens', 'Bearer TEST-KEY', '2023-06-01',
                         {'model': MODEL, 'messages': [{'role': 'user', 'content': 'Hi'}]})]


def test_remote_pi_probe_uses_shared_module_without_checkout(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path), PI_CODING_AGENT_DIR=str(tmp_path / '.pi/agent'))
    env.pop('PYTHONPATH', None)
    for key in ('LITELLM_API_KEY', 'LITELLM_BASE_URL'):
        env.pop(key, None)
    source = connection.guest_source(HARNESS / 'pi/guest_probe.py')
    proc = subprocess.run([sys.executable, '-B', '-c', source], cwd=tmp_path,
                          env=env, input=json.dumps({'url': None, 'key': None, 'timeout': 1}),
                          capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)['desired_endpoint']['status'] == 'not checked'
    assert not (tmp_path / '.pi').exists()


def test_output_limit_uses_known_minimum_with_unknown_tier():
    warnings = []
    assert host.select_limit({'known': {'max_output_tokens': 16384}, 'unknown': {}},
                             'max_output_tokens', None, warnings) == 16384
    assert warnings


def test_normal_gateway_discovery_uses_real_cli_entrypoint(tmp_path, monkeypatch):
    # A console entry point is allowed to rely on real stdio file descriptors.
    # The older runpy + StringIO guard cannot run this program, even though
    # the supported env queries themselves are non-mutating.
    cli = tmp_path / 'infer-stack'
    cli.write_text('#!' + sys.executable + '\n'
                   'import sys\n'
                   'assert sys.stdout.fileno() >= 0\n'
                   'assert len(sys.argv) == 3 and sys.argv[1] == "env"\n'
                   'values = {"OPENAI_BASE_URL": "http://127.0.0.1:14042/v1", '
                   '"LITELLM_PORT": "14042", "LITELLM_MASTER_KEY": ' + repr(KEY) + '}\n'
                   'print(values[sys.argv[2]])\n')
    cli.chmod(0o700)
    monkeypatch.setattr(connection.shutil, 'which', lambda name: str(cli))
    def model_list(url, key, timeout):
        assert url == 'http://127.0.0.1:14042/v1' and key == KEY
        return {'status': 'ok', 'models': [MODEL]}
    monkeypatch.setattr(connection, 'models', model_list)
    args = host.build_parser().parse_args(['--list-models'])
    result = host.configure(args)
    assert result['status'] == 'ok' and result['models'] == [MODEL]
    assert result['infer_stack']['query_mode'] == 'installed CLI'
    assert all(v == 'ok' for v in result['infer_stack']['query_status'].values())
    assert KEY not in json.dumps(result)


def test_gateway_query_failure_has_safe_specific_diagnostics(monkeypatch):
    monkeypatch.setattr(connection.shutil, 'which', lambda name: '/installed/bin/infer-stack')
    replies = {
        'OPENAI_BASE_URL': (2, KEY),
        'LITELLM_PORT': (0, KEY),
        'LITELLM_MASTER_KEY': (0, 'noise\n' + KEY),
    }
    monkeypatch.setattr(connection, 'run', lambda argv, timeout: replies[argv[-1]])
    result = host.configure(host.build_parser().parse_args(['--list-models']))
    assert result['status'] == 'blocked'
    assert result['infer_stack']['query_status'] == {
        'OPENAI_BASE_URL': 'command failed (exit 2)',
        'LITELLM_PORT': 'invalid port',
        'LITELLM_MASTER_KEY': 'multiple output lines',
    }
    assert result['infer_stack']['port_query'] is None
    assert KEY not in json.dumps(result)
    assert not any('unsupported gateway URL' in w for w in result['warnings'])


def test_explicit_dry_run_keeps_guard_and_discards_blocked_output(monkeypatch):
    monkeypatch.setattr(connection.shutil, 'which', lambda name: '/installed/bin/infer-stack')
    monkeypatch.setattr(connection, 'installed_python', lambda executable: sys.executable)
    calls = []
    def guarded(argv, timeout, data):
        assert argv[:2] == [sys.executable, '-B']
        assert Path(argv[2]).name == 'stack_probe.py'
        executable, name = json.loads(data)
        calls.append(name)
        return 76, KEY
    monkeypatch.setattr(connection, 'run', guarded)
    result = host.configure(host.build_parser().parse_args(['--list-models', '--dry-run']))
    assert result['status'] == 'blocked'
    assert set(calls) == {'OPENAI_BASE_URL', 'LITELLM_PORT', 'LITELLM_MASTER_KEY'}
    assert result['infer_stack']['query_mode'] == 'read-only guard'
    assert not result['infer_stack']['key_available']
    assert KEY not in json.dumps(result)
