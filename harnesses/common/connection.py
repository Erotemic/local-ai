"""Shared host-side connection discovery for explicitly configured harnesses.

Uses installed aivm and infer-stack read-only queries, never provisions or
changes their state. The gateway credential is returned separately, not logged.
"""
import ipaddress
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit, urlunsplit

from .gateway import models, safe_url

HERE = Path(__file__).resolve().parent


def run(argv, timeout, data=None):
    try:
        proc = subprocess.run(argv, input=data, text=True, capture_output=True,
                              timeout=timeout, env=dict(os.environ, NO_COLOR='1',
                              PYTHONDONTWRITEBYTECODE='1', LC_ALL='C'))
        return proc.returncode, proc.stdout
    except (OSError, subprocess.TimeoutExpired):
        return -1, ''


def installed_python(executable):
    """Use the installed CLI environment, including uv/pipx installations."""
    try:
        with open(executable) as stream:
            line = stream.readline().strip()
        words = shlex.split(line[2:]) if line.startswith('#!') else []
        if words and 'python' in Path(words[0]).name:
            return words[0]
    except (OSError, UnicodeError, ValueError):
        pass
    return None


def query_aivm(args, report):
    executable = shutil.which('aivm')
    report['aivm_executable'] = executable
    interpreter = args.aivm_python or (installed_python(executable) if executable else None)
    if not interpreter:
        report['warnings'].append('Cannot find aivm Python environment; use --aivm-python /path/to/python.')
        return None
    code, output = run([interpreter, '-B', str(HERE / 'aivm_probe.py')],
                       args.timeout, json.dumps([args.aivm_config, args.vm]))
    try:
        result = json.loads(output)
    except (ValueError, TypeError):
        report['warnings'].append('aivm API probe failed; no raw command output shown (may contain secrets).')
        return None
    if code or 'error' in result:
        report['warnings'].append('aivm discovery: ' + result.get('error', 'failed') + '; ' + result.get('hint', ''))
        return None
    report['aivm'] = result
    return result


def query_stack(args, report, *, guarded=True):
    """Query the public infer-stack CLI, keeping credentials out of reports.

    Ordinary setup uses the executable exactly as the operator would. Only
    callers promising a strictly read-only inspection need the Python audit
    wrapper; that wrapper is deliberately not a normal client dependency.
    """
    executable = shutil.which('infer-stack')
    report['infer_stack_executable'] = executable
    if not executable:
        report['warnings'].append('infer-stack is not on PATH; run this recipe on the model host.')
        return None, None
    interpreter = args.infer_stack_python
    if guarded:
        interpreter = interpreter or installed_python(executable)
        if not interpreter:
            report['warnings'].append('Cannot locate infer-stack Python environment; use --infer-stack-python. No unguarded CLI queries were run.')
            return None, None
    prefix = [interpreter, '-B', executable] if interpreter else [executable]
    values = {}
    statuses = {}
    for name in ('OPENAI_BASE_URL', 'LITELLM_PORT', 'LITELLM_MASTER_KEY'):
        if guarded:
            code, output = run([interpreter, '-B', str(HERE / 'stack_probe.py')],
                               args.timeout, json.dumps([executable, name]))
        else:
            code, output = run(prefix + ['env', name], args.timeout)
        # Do not echo raw stdout/stderr: even failed env queries may contain
        # credentials. Distinguish a failed command from invalid output.
        value = output.strip()
        if guarded and code == 76:
            status = 'operation blocked by the read-only guard'
        elif code == -1:
            status = 'could not execute or timed out'
        elif code != 0:
            status = f'command failed (exit {code})'
        elif not value:
            status = 'empty value'
        elif len(value.splitlines()) != 1:
            status = 'multiple output lines'
        else:
            values[name] = value
            status = 'ok'
        statuses[name] = status
        if status != 'ok' and (name != 'LITELLM_PORT' or (guarded and code == 76)):
            report['warnings'].append(f'infer-stack env {name}: {status}.')
    url = values.get('OPENAI_BASE_URL')
    key = values.get('LITELLM_MASTER_KEY')
    # The URL is authoritative; LITELLM_PORT is optional. Never include an
    # arbitrary string returned for the port query in a shareable report.
    reported_port = values.get('LITELLM_PORT')
    if reported_port is not None:
        try:
            if not 1 <= int(reported_port) <= 65535:
                raise ValueError
        except ValueError:
            reported_port = None
            statuses['LITELLM_PORT'] = 'invalid port'
            report['warnings'].append('infer-stack env LITELLM_PORT returned an invalid port; URL port takes precedence.')
    report['infer_stack'] = {'url': safe_url(url) if url else None,
                             'port_query': reported_port,
                             'key_available': bool(key),
                             'query_mode': 'read-only guard' if guarded else 'installed CLI',
                             'query_status': statuses}
    if not url:
        # The previous generic invalid-URL warning obscured command failures.
        return None, None
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError('invalid gateway URL')
        port = parsed.port or (443 if parsed.scheme == 'https' else 80)
        if reported_port and int(reported_port) != port:
            report['warnings'].append('LITELLM_PORT disagrees with OPENAI_BASE_URL; URL port takes precedence.')
    except (ValueError, TypeError):
        report['warnings'].append('infer-stack returned an unsupported gateway URL/port; endpoint checks skipped.')
        return None, None
    report['host_gateway'] = models(url, key, args.timeout) if key else {'status': 'missing key'}
    if report['host_gateway']['status'] != 'ok':
        report['warnings'].append('Host authenticated model discovery: ' + report['host_gateway']['status'])
    return url, key


def host_local_url(url):
    hostname = urlsplit(url).hostname
    try:
        return ipaddress.ip_address(hostname).is_loopback or ipaddress.ip_address(hostname).is_unspecified
    except ValueError:
        return hostname == 'localhost'


def desired_url(url, gateway):
    parsed = urlsplit(url)
    hostname = gateway if host_local_url(url) else parsed.hostname
    if not hostname:
        raise ValueError('no VM gateway address')
    host = '[' + hostname + ']' if ':' in hostname else hostname
    netloc = host + (':' + str(parsed.port) if parsed.port else '')
    path = parsed.path.rstrip('/')
    if path.endswith('/v1'):
        path = path[:-3]
    return urlunsplit((parsed.scheme, netloc, path, '', ''))


def query_live_network(args, vm, report):
    """Inspect system libvirt without applying policy or requesting sudo."""
    prefix = ['virsh', '--readonly', '-c', 'qemu:///system']
    name = vm['network']['name']
    code, info = run(prefix + ['net-info', name], args.timeout)
    if code or not any(line.split(':', 1)[0].strip() == 'Active' and line.split(':', 1)[1].strip() == 'yes'
                       for line in info.splitlines() if ':' in line):
        report['notes'].append('Live libvirt network unavailable or inactive; no sudo or network activation attempted.')
        return None
    code, output = run(prefix + ['net-dumpxml', name], args.timeout)
    if code:
        report['notes'].append('Live libvirt network XML unavailable.')
        return None
    try:
        root = ET.fromstring(output)
        ipv4 = next(node for node in root.findall('ip') if node.get('family', 'ipv4') == 'ipv4')
        gateway = str(ipaddress.IPv4Address(ipv4.attrib['address']))
        subnet = str(ipaddress.IPv4Network((gateway, ipv4.get('prefix') or ipv4.attrib['netmask']), strict=False))
        bridge_node = root.find('bridge')
        result = {'name': name, 'gateway_ip': gateway, 'subnet_cidr': subnet,
                  'bridge': bridge_node.get('name') if bridge_node is not None else None}
    except (ET.ParseError, StopIteration, ValueError, KeyError):
        report['warnings'].append('Cannot parse live libvirt network IPv4 configuration.')
        return None
    report['live_network'] = result
    return result


def check_network_drift(vm, live, report):
    drift = []
    endpoint_drift = []
    configured = vm['network']
    if live:
        for field in ('gateway_ip', 'subnet_cidr', 'bridge'):
            if live.get(field) != configured.get(field):
                message = 'Configured ' + field + '=' + str(configured.get(field)) + '; live libvirt=' + str(live.get(field))
                drift.append(message)
                if field != 'bridge':
                    endpoint_drift.append(message)
    cached = vm.get('cached_ip')
    if cached:
        try:
            if ipaddress.ip_address(cached) not in ipaddress.ip_network(configured['subnet_cidr'], strict=False):
                message = 'Cached VM address ' + cached + ' is outside configured subnet ' + configured['subnet_cidr']
                drift.append(message)
                endpoint_drift.append(message)
        except (ValueError, KeyError):
            drift.append('Cannot validate cached VM address against configured subnet')
            endpoint_drift.append(drift[-1])
    report['network_drift'] = drift
    report['endpoint_drift'] = endpoint_drift
    if drift:
        report['warnings'].append('VM network configuration differs from live state; firewall change proposals are withheld pending reconciliation.')
    if endpoint_drift:
        report['warnings'].append('Endpoint addressing also disagrees; harness endpoint changes are withheld.')
    elif drift:
        report['notes'].append('Only the bridge name differs; a harness may use the direct endpoint if guest connectivity and credentials are verified. Host network configuration is left unchanged.')
    return not drift


def inspect_network(args, vm, url, report):
    parsed = urlsplit(url)
    port = parsed.port or (443 if parsed.scheme == 'https' else 80)
    endpoint = f'{parsed.hostname}:{port}'
    firewall = vm['firewall']
    present = endpoint in firewall.get('allow_tcp_endpoints', [])
    report['connection'] = {'provider_url': url, 'endpoint': endpoint,
                            'endpoint_exception_present': present,
                            'firewall_enabled': firewall['enabled'],
                            'preview_safe': not report.get('network_drift'),
                            'endpoint_preview_safe': not report.get('endpoint_drift', report.get('network_drift'))}
    if not present and report['connection']['preview_safe']:
        report['proposed_changes'].append('Add ' + endpoint + ' to network ' + vm['network']['name'] + ' firewall.allow_tcp_endpoints (preserve other entries).')
    if not firewall['enabled']:
        report['notes'].append('aivm firewall is disabled; preserve that setting. Endpoint exceptions are currently inactive.')
    if str(port) in {str(value) for value in firewall.get('allow_tcp_ports', [])}:
        report['notes'].append('A broad TCP port exception already covers this port; preserve it, but prefer a precise endpoint for setup.')
    report['notes'].append('Firewall configuration is desired state; live nftables enforcement is not inspected.')
    code, output = run(['ss', '-H', '-ltn', f'sport = :{port}'], args.timeout)
    if code == 0:
        report['listeners'] = [line.split()[3] for line in output.splitlines() if len(line.split()) >= 5]
        if report['listeners'] and all(v.startswith(('127.', '[::1]:')) for v in report['listeners']):
            report['warnings'].append('Visible host listeners are loopback-only. Docker DNAT may provide additional reachability; the guest probe is authoritative.')
    else:
        report['notes'].append('Host listener inspection unavailable (ss).')


def ssh_argv(args, vm, report):
    cached = vm.get('cached_ip')
    try:
        cached = str(ipaddress.ip_address(cached)) if cached else None
    except ValueError:
        cached = None
    target = args.ssh_target or cached or vm['vm']
    # No aivm ssh: it prepares mounts/firewall. Existing SSH aliases are allowed,
    # but suppress hooks, proxy commands, forwarding and connection multiplexing.
    argv = ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'UpdateHostKeys=no', '-o', 'ControlMaster=no', '-o', 'ControlPath=none',
            '-o', 'PermitLocalCommand=no', '-o', 'ProxyCommand=none', '-o', 'ProxyJump=none',
            '-o', 'ForwardAgent=no', '-o', 'AddKeysToAgent=no', '-o', 'ClearAllForwardings=yes',
            '-o', f'ConnectTimeout={args.timeout}', '-o', 'ConnectionAttempts=1']
    known_hosts = vm.get('known_hosts')
    if known_hosts and Path(known_hosts).exists():
        argv += ['-o', 'UserKnownHostsFile=' + str(Path(known_hosts).expanduser())]
    identity = vm.get('identity')
    if identity:
        argv += ['-i', str(Path(identity).expanduser()), '-o', 'IdentitiesOnly=yes']
    if not args.ssh_target:
        argv += ['-l', vm['guest_user']]
    report['ssh_target'] = target
    report['ssh_address_source'] = 'explicit override' if args.ssh_target else ('cached aivm IP' if cached else 'existing VM SSH alias')
    return argv + ['--', target]


def add_connection_args(parser):
    parser.add_argument('--vm', default='', help='Override the active/single VM')
    parser.add_argument('--aivm-config', help='Existing aivm config store path')
    parser.add_argument('--aivm-python', help='Python interpreter with aivm installed')
    parser.add_argument('--infer-stack-python', help='Python interpreter with infer-stack installed')
    parser.add_argument('--ssh-target', help='Existing SSH alias or user@address')
    parser.add_argument('--timeout', type=int, default=10, help='Per-command/network timeout in seconds')


def resolve_connection(args, vm, url, report):
    """Derive a VM-reachable gateway root, preserving URL path prefixes."""
    if not vm or not url:
        return None
    try:
        live = query_live_network(args, vm, report)
        check_network_drift(vm, live, report)
        gateway = (live or vm['network']).get('gateway_ip')
        desired = desired_url(url, gateway)
        if host_local_url(url):
            report['connection_gateway'] = gateway
        report['endpoint_source'] = 'live libvirt network' if live else 'configured network (not verified live)'
        inspect_network(args, vm, desired, report)
        return desired
    except ValueError:
        report['warnings'].append('Cannot derive guest endpoint from gateway configuration.')
        return None


def guest_source(path):
    """Ship the shared, stdlib-only guest gateway module and recipe via SSH."""
    source = (HERE / 'gateway.py').read_text()
    return ('import types,sys\n'
            'sys.modules["common"]=types.ModuleType("common")\n'
            'module=types.ModuleType("common.gateway")\n'
            'sys.modules["common.gateway"]=module\n'
            'exec(' + repr(source) + ',module.__dict__)\n' + Path(path).read_text())
