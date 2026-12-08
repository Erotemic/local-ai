#!/usr/bin/env python3
"""Read-only host diagnostics for the aivm → LiteLLM → pi connection."""
import argparse
import json
from pathlib import Path
import shlex
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common.connection import (run, installed_python, query_aivm, query_stack,
                               host_local_url, desired_url, query_live_network,
                               check_network_drift, inspect_network, ssh_argv,
                               add_connection_args, resolve_connection, guest_source)
from common.gateway import capabilities
from preferences import (desired_preferences, differences, effort_verified,
                         PACKAGE_VERSIONS, MIN_PI_VERSION, THINKING_LEVELS)

HERE = Path(__file__).resolve().parent
PACKAGES = tuple(PACKAGE_VERSIONS)
BASELINE = json.loads((HERE / 'preferences.json').read_text())
SUBAGENT_CONFIG = json.loads((HERE / 'subagent-config.json').read_text())


def compaction_override(args):
    return {name: value for name, value in (
        ('reserveTokens', getattr(args, 'compaction_reserve', None)),
        ('keepRecentTokens', getattr(args, 'keep_recent_tokens', None)),
    ) if value is not None}


def token_count(value):
    count = int(value)
    if not 0 <= count < 2**53:
        raise argparse.ArgumentTypeError('expected a non-negative JavaScript-safe integer')
    return count


def inspect_pi(args, vm, url, key, report):
    if args.skip_guest:
        report['notes'].append('Guest checks skipped by request.')
        return
    payload = {'url': url, 'key': key, 'timeout': args.timeout, 'provider': args.provider,
               'model': args.model, 'preferences': desired_preferences(BASELINE, args.provider, args.model, getattr(args, 'effort', None)),
               'compaction_override': compaction_override(args),
               'package_names': list(PACKAGE_VERSIONS), 'subagent_config': SUBAGENT_CONFIG}
    script = guest_source(HERE / 'guest_probe.py')
    argv = ssh_argv(args, vm, report) + ['python3 -B -c ' + shlex.quote(script)]
    code, output = run(argv, args.timeout * 3, json.dumps(payload))
    try:
        guest = json.loads(output)
    except ValueError:
        report['warnings'].append('Guest SSH probe failed; check existing SSH access/host keys, or use --ssh-target user@address. No SSH configuration was changed.')
        return
    if code or 'error' in guest:
        report['warnings'].append('Guest pi inspection failed: ' + guest.get('error', 'SSH failure'))
        return
    report['pi'] = guest
    connection = report.get('connection', {})
    routes = guest.get('default_routes')
    if routes and report.get('connection_gateway'):
        best = [route['gateway'] for route in routes if route['metric'] == routes[0]['metric']]
        if report['connection_gateway'] not in best:
            report.setdefault('network_drift', []).append('Guest default gateway(s) ' + ', '.join(best) + ' differ from selected host gateway ' + report['connection_gateway'])
            report['warnings'].append('Guest routing disagrees with the selected network; endpoint/firewall changes are withheld.')
            connection['preview_safe'] = False
            connection['endpoint_preview_safe'] = False
            # Policy preview was derived before the guest routing probe.
            report['proposed_changes'] = [change for change in report['proposed_changes']
                                          if not change.startswith('Add ' + connection.get('endpoint', '') + ' to network ')]
    changes = report['proposed_changes']
    if not guest['pi_path']:
        changes.append('Provision pi through aivm before applying personal settings.')
    version = guest.get('pi_version')
    try:
        if tuple(int(part) for part in version.split('.')[:3]) < MIN_PI_VERSION:
            changes.append('Upgrade pi to the recipe-tested baseline >=1.4.0.')
    except (AttributeError, ValueError):
        report['notes'].append('Pi version unavailable from installation metadata; setup will verify it before applying preferences.')
    for package in PACKAGES:
        if guest.get('package_versions', {}).get(package) != PACKAGE_VERSIONS[package]:
            changes.append('Install personal pi package npm:' + package + '@' + PACKAGE_VERSIONS[package] + '.')
    if guest['theme'] != 'dark':
        changes.append('Set pi theme to dark.')
    provider = args.provider or guest['provider']
    if guest['defaultProvider'] != provider:
        changes.append('Select default pi provider ' + provider + '.')
    endpoint_safe = connection.get('endpoint_preview_safe', connection.get('preview_safe', False))
    if url and endpoint_safe and guest['baseUrl'] != url:
        changes.append('Set pi provider URL to ' + url + ' (direct host endpoint).')
    if url and endpoint_safe and url.startswith('http:') and not guest['allowInsecureHttp']:
        changes.append('Enable allowInsecureHttp for this explicit non-loopback HTTP provider.')
    if guest['credential_matches'] is False:
        changes.append('Synchronize guest credential from infer-stack (values redacted).')
    elif guest['credential_matches'] is None:
        report['warnings'].append('Guest credential could not be compared without executing a credential command or missing environment; setup must resolve it.')
    model = args.model or guest['defaultModel']
    report['selected_model'] = model
    if args.model and args.model != guest['defaultModel']:
        changes.append('Set pi defaultModel to ' + args.model + '.')
    preferences = desired_preferences(
        BASELINE, provider, model, getattr(args, 'effort', None),
        compaction_override=compaction_override(args))
    report['desired_preferences'] = preferences
    for path, value in differences(guest.get('preferences', {}), preferences):
        if path not in ('theme', 'defaultProvider', 'defaultModel'):
            changes.append('Set pi ' + path + ' to ' + json.dumps(value) + '.')
    for path, value in differences(guest.get('subagent_config', {}), SUBAGENT_CONFIG):
        changes.append('Set pi-subagents config ' + path + ' to ' + json.dumps(value) + '.')
    probe = guest['desired_endpoint']
    if probe['status'] != 'ok':
        report['warnings'].append('Guest → desired endpoint model discovery: ' + probe['status'])
        if probe['status'] in ('URLError', 'TimeoutError'):
            report['notes'].append('Before setup, verify the gateway is published on the VM-reachable host address and check live firewall rules; a config exception alone does not create a listener.')
    elif not model:
        report['warnings'].append('No default model selected; pass --model to preview a choice.')
    elif model not in probe['models']:
        report['warnings'].append('Selected model is absent from gateway model discovery: ' + model)
    if guest.get('current_endpoint', {}).get('status') == 'ok':
        report['notes'].append('The currently configured pi endpoint passed authenticated model discovery using the guest credential.')


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    add_connection_args(parser)
    parser.add_argument('--provider', help='Pi provider to inspect; default: existing default/only provider')
    parser.add_argument('--model', help='Desired model; default: preserve guest selection')
    parser.add_argument('--effort', choices=THINKING_LEVELS,
                        help='Concrete Pi startup level; default: medium from preferences.json. Use xhigh for Qwen4, not the adaptive /effort max alias.')
    parser.add_argument('--compaction-reserve', type=token_count,
                        help='Selected provider/model compaction reserve; omitted preserves existing setting')
    parser.add_argument('--keep-recent-tokens', type=token_count,
                        help='Selected provider/model recent-token retention; omitted preserves existing setting')
    parser.add_argument('--skip-guest', action='store_true')
    parser.add_argument('--json', action='store_true', help='Print a shareable report with credentials omitted')
    return parser


def collect(args):
    report = {'read_only': True, 'warnings': [], 'notes': [], 'proposed_changes': []}
    vm = query_aivm(args, report)
    url, key = query_stack(args, report)
    desired = resolve_connection(args, vm, url, report)
    if vm:
        inspect_pi(args, vm, desired, key, report)
    if args.model and report.get('host_gateway', {}).get('status') == 'ok' and args.model not in report['host_gateway']['models']:
        report['warnings'].append('Requested model is absent from host model discovery: ' + args.model)
    if not vm or not url:
        report['notes'].append('Discovery is incomplete; the proposed change list is partial.')
    model = args.model or report.get('selected_model')
    if url and key and model:
        report['model_capabilities'] = capabilities(url, key, args.timeout, model)
        effort = args.effort or BASELINE['defaultThinkingLevel']
        if not effort_verified(report['model_capabilities'], effort):
            report['warnings'].append('Gateway metadata does not confirm requested effort ' + effort + '. Setup can save the local preference, but pi may hide or clamp it until gateway reasoning metadata is corrected; runtime support is unverified.')
        # A read-only, advisory budget check: these are gateway declarations,
        # not a runtime generation test, and project settings can override them.
        current = report.get('pi', {}).get('compaction', {}).get('effective')
        if current is not None or compaction_override(args):
            budgets = {'reserveTokens': 16384, 'keepRecentTokens': 20000,
                       **(current or {}), **compaction_override(args)}
            report['proposed_compaction'] = budgets
            context = report['model_capabilities'].get('max_input_tokens')
            output = report['model_capabilities'].get('max_output_tokens')
            reserve = budgets['reserveTokens']
            if output is not None and reserve < output:
                report['warnings'].append(f'Compaction reserve {reserve} is smaller than advertised max output {output}; long prompts may leave insufficient generation headroom.')
            if context is not None and reserve >= context:
                report['warnings'].append(f'Compaction reserve {reserve} meets or exceeds advertised context {context}; choose a smaller reserve.')
            if context is not None and reserve + budgets['keepRecentTokens'] >= context:
                report['warnings'].append('Compaction reserve plus retained recent tokens meets or exceeds the advertised context window.')
    return report, url, key


def main():
    parser = build_parser()
    args = parser.parse_args()
    if args.timeout < 1:
        parser.error('--timeout must be positive')
    report, _, _ = collect(args)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print('Pi host doctor — read only; no configuration changes or generation requests')
        for name in ('aivm_executable', 'infer_stack_executable', 'aivm', 'infer_stack', 'live_network', 'network_drift', 'endpoint_source', 'connection', 'listeners', 'ssh_target', 'ssh_address_source', 'host_gateway', 'pi', 'model_capabilities', 'proposed_compaction'):
            if name in report:
                print('\n' + name + ':')
                print(json.dumps(report[name], indent=2))
        for name in ('proposed_changes', 'warnings', 'notes'):
            print('\n' + name.replace('_', ' ').capitalize() + ':')
            for item in report[name]:
                print('  - ' + item)
            if not report[name]:
                print('  (none)')
    # Optional diagnostics warn rather than fail bootstrap scripts.
    return 0


if __name__ == '__main__':
    sys.exit(main())
