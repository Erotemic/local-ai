#!/usr/bin/env python3
"""Configure claude-local.sh in an existing aivm guest from infer-stack."""
import argparse
import json
from pathlib import Path
import shlex
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from common import connection, gateway
from claude.guest_setup import TIERS


def positive_int(value):
    n = int(value)
    if not 0 < n < 2**53:
        raise argparse.ArgumentTypeError('expected a positive integer')
    return n


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    connection.add_connection_args(parser)
    select = parser.add_mutually_exclusive_group(required=True)
    select.add_argument('--model', help='Exact served infer-stack endpoint alias')
    select.add_argument('--list-models', action='store_true', help='List gateway aliases without connecting to the VM')
    for tier in TIERS:
        parser.add_argument('--' + tier.lower() + '-model', help='Optional tier alias; defaults to --model')
    parser.add_argument('--context-tokens', type=positive_int, help='Explicit context override, at most the smallest advertised window')
    parser.add_argument('--max-output-tokens', type=positive_int, help='Explicit output override, at most the smallest advertised completion ceiling')
    parser.add_argument('--subagents', type=positive_int, default=1, help='Concurrent subagents per session (default: 1)')
    parser.add_argument('--no-install', action='store_true', help='Require an existing Claude Code installation')
    parser.add_argument('--install-timeout', type=positive_int, default=300, help='Timeout per download/install command in seconds')
    parser.add_argument('--dry-run', action='store_true', help='Read-only preview; no installation or launcher writes')
    parser.add_argument('--json', action='store_true', help='Print a credential-free JSON report')
    return parser


def select_limit(metadata, field, override, warnings):
    values = [info.get(field) for info in metadata.values()]
    known = [v for v in values if type(v) is int and v > 0]
    ceiling = min(known) if known else None
    if override is not None:
        if ceiling is not None and override > ceiling:
            raise ValueError('Explicit ' + field + ' exceeds an advertised route limit.')
        if len(known) != len(values):
            warnings.append(field + ' not advertised for every selected alias; using the explicit operator value.')
        return override
    if len(known) == len(values) and known:
        return ceiling
    if field == 'max_input_tokens':
        raise ValueError('Context metadata missing for a selected alias; supply --context-tokens explicitly.')
    if ceiling is not None:
        warnings.append('Output limit missing for some selected aliases; using the smallest known limit, unknown routes are unverified.')
        return ceiling
    warnings.append('No output limit advertised; leaving Claude Code output default unless --max-output-tokens is supplied.')
    return None


def configure(args):
    report = {'status': 'blocked', 'warnings': [], 'notes': [], 'proposed_changes': []}
    url, key = connection.query_stack(args, report, guarded=args.dry_run)
    if not url or not key or report.get('host_gateway', {}).get('status') != 'ok':
        report['error'] = 'Cannot query infer-stack gateway. Run on its host with an existing reachable gateway.'
        return report
    available = report['host_gateway']['models']
    if args.list_models:
        report.update(status='ok', models=sorted(set(available)))
        return report
    tiers = {tier: getattr(args, tier.lower() + '_model') or args.model for tier in TIERS}
    aliases = sorted({args.model, *tiers.values()})
    report['selected_model'] = args.model
    report['tiers'] = tiers
    if not set(aliases) <= set(available):
        report['error'] = 'Selected aliases are not served by infer-stack; acquire the endpoint(s) first or use --list-models.'
        report['missing_models'] = sorted(set(aliases) - set(available))
        return report
    metadata = {alias: gateway.capabilities(url, key, args.timeout, alias) for alias in aliases}
    report['model_capabilities'] = metadata
    try:
        context = select_limit(metadata, 'max_input_tokens', args.context_tokens, report['warnings'])
        output = select_limit(metadata, 'max_output_tokens', args.max_output_tokens, report['warnings'])
        if output is not None and output >= context:
            raise ValueError('Output ceiling must be smaller than the context window; select a smaller explicit output ceiling.')
    except ValueError as exc:
        report['error'] = str(exc)
        return report
    report['context_tokens'] = context
    report['output_tokens'] = output
    vm = connection.query_aivm(args, report)
    desired = connection.resolve_connection(args, vm, url, report)
    if not desired or not report.get('connection', {}).get('endpoint_preview_safe'):
        report['error'] = 'Cannot safely derive the VM-reachable gateway. Resolve VM addressing or connectivity first.'
        return report
    payload = {'url': desired, 'key': key, 'model': args.model, 'tiers': tiers,
               'context_tokens': context, 'output_tokens': output, 'subagents': args.subagents,
               'connection_gateway': report.get('connection_gateway'),
               'timeout': args.timeout, 'install_timeout': args.install_timeout,
               'install': not args.no_install, 'dry_run': args.dry_run}
    argv = connection.ssh_argv(args, vm, report) + ['python3 -B -c ' + shlex.quote(connection.guest_source(HERE / 'guest_setup.py'))]
    # Never put keys on argv, in shared files, or in raw SSH diagnostics.
    code, output = connection.run(argv, args.timeout * 5 + (0 if args.dry_run else 2 * args.install_timeout) + 30, json.dumps(payload))
    try:
        guest = json.loads(output)
        if not isinstance(guest, dict):
            raise ValueError('unexpected guest result')
    except ValueError:
        report['error'] = 'Guest setup failed or disconnected; check existing SSH access and retry.'
        return report
    # Guest emits only selected non-secret fields. Do not forward raw stderr.
    report['guest'] = guest
    report['status'] = 'ok' if code == 0 and guest.get('status') == 'ok' else 'blocked'
    return report



def print_summary(report, dry_run):
    guest = report.get('guest', {})
    vm = report.get('aivm', {})
    if report.get('selected_model'):
        print('Model: ' + report['selected_model'])
        for tier, alias in report['tiers'].items():
            if alias != report['selected_model']:
                print(f'  {tier.lower()}: {alias}')
    if vm.get('vm'):
        print('VM: ' + vm['vm'])
    if report.get('connection'):
        print('Gateway: ' + report['connection']['provider_url'])
    if 'context_tokens' in report:
        print(f"Context: {report['context_tokens']:,} tokens")
        output = report['output_tokens']
        print('Completion ceiling: ' + (f'{output:,} tokens' if output is not None else 'client default (not advertised)'))
    if guest.get('claude_version'):
        print('Claude Code: ' + guest['claude_version'])
    elif guest.get('will_install_claude') and dry_run:
        print('Claude Code: would install using the native installer')
    if guest.get('launcher'):
        print('Launcher: ' + guest['launcher'] + (' (' + guest['change'] + ')' if guest.get('change') else ''))
    for warning in report['warnings'] + guest.get('warnings', []):
        print('Warning: ' + warning)
    if report['status'] != 'ok':
        print('Blocked: ' + (report.get('error') or guest.get('error') or 'Guest setup failed.'))
        print('Use --json for the complete credential-free report.')

def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.timeout < 1:
        parser.error('--timeout must be positive')
    report = configure(args)
    if args.list_models and report['status'] == 'ok' and not args.json:
        print('\n'.join(report['models']))
    elif args.json:
        print(json.dumps(report, indent=2))
    else:
        print_summary(report, args.dry_run)
    if report['status'] != 'ok':
        return 1
    if not args.list_models and not args.json:
        if args.dry_run:
            print('Preview only. No guest changes made.')
        else:
            print('In the VM, run claude-local.sh from your project directory (or ~/.local/bin/claude-local.sh).')
    return 0


if __name__ == '__main__':
    sys.exit(main())
