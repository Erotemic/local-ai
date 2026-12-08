"""Sent through SSH; reports only selected, non-secret pi fields."""
import json
import copy
import hashlib
import os
from pathlib import Path
import shutil
import sys


if '__file__' in globals():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common.gateway import gateway_json, models, capabilities, safe_url, default_routes


def compaction_settings(settings, model_key):
    """Report only the selected model's agent-directory compaction settings."""
    raw = settings.get('compaction')
    raw = raw if isinstance(raw, dict) else {}
    overrides = raw.get('modelOverrides')
    override = overrides.get(model_key, {}) if isinstance(overrides, dict) else {}
    override = override if isinstance(override, dict) else {}
    fields = ('reserveTokens', 'keepRecentTokens')
    def selected_numbers(obj):
        return {k: obj[k] for k in fields if type(obj.get(k)) is int and 0 <= obj[k] < 2**53}
    ordinary = selected_numbers(raw)
    specific = selected_numbers(override)
    return {'enabled': raw.get('enabled', True) is not False,
            'model_key': model_key, 'ordinary': ordinary, 'override': specific,
            'effective': {'reserveTokens': 16384, 'keepRecentTokens': 20000,
                          **ordinary, **specific}}


def inspect_guest(payload):
    root = Path(os.environ.get('PI_CODING_AGENT_DIR') or Path.home() / '.pi/agent')
    settings_path = root / 'settings.json'
    settings_bytes = settings_path.read_bytes() if settings_path.exists() else b''
    settings = json.loads(settings_bytes) if settings_bytes else {}
    auth_path = root / 'auth.json'
    auth_bytes = auth_path.read_bytes() if auth_path.exists() else b''
    auth = json.loads(auth_bytes) if auth_bytes else {}
    providers = settings.get('litellm', {}).get('providers', {})
    provider = payload.get('provider')
    if not provider:
        provider = settings.get('defaultProvider')
        if not provider or provider not in providers:
            provider = next(iter(providers)) if len(providers) == 1 else (provider or 'litellm')
    config = providers.get(provider, {})
    credentials = auth.get(provider, {})
    key = credentials.get('key') or config.get('apiKey')
    source = 'auth.json' if credentials.get('key') else 'settings.json'
    if isinstance(key, str) and key.startswith('$'):
        key = os.environ.get(key[1:])
        source += ' environment reference'
    elif isinstance(key, str) and key.startswith('!'):
        key = None
        source += ' command reference (not executed)'
    elif not key:
        key = os.environ.get('LITELLM_API_KEY')
        source = 'environment or unavailable'
    url = credentials.get('env', {}).get('LITELLM_BASE_URL') or config.get('baseUrl') or os.environ.get('LITELLM_BASE_URL')
    packages = settings.get('packages', [])
    # Only report recipe-owned settings; never return the full settings object.
    desired = copy.deepcopy(payload.get('preferences', {}))
    model = payload.get('model') or settings.get('defaultModel')
    if model and desired:
        model_key = provider + '/' + model
        level = desired['defaultThinkingLevel']
        desired['modelThinkingLevels'] = {model_key: level}
        desired['pi-effort'] = {'modelEffort': {model_key: level}}
        if payload.get('compaction_override'):
            overrides = desired.setdefault('compaction', {}).setdefault('modelOverrides', {})
            overrides.setdefault(model_key, {}).update(payload['compaction_override'])
    def selected(current, template):
        return {name: selected(current.get(name, {}) if isinstance(current.get(name), dict) else {}, value)
                if isinstance(value, dict) else current.get(name)
                for name, value in template.items()}
    subagent_path = root / 'extensions/subagent/config.json'
    subagent_bytes = subagent_path.read_bytes() if subagent_path.exists() else b''
    subagent_config = json.loads(subagent_bytes) if subagent_bytes else {}
    result = {
        'settings_path': str(settings_path), 'settings_exists': settings_path.exists(),
        'settings_revision': hashlib.sha256(settings_bytes).hexdigest(),
        'auth_revision': hashlib.sha256(auth_bytes).hexdigest(),
        'pi_path': shutil.which('pi') or (str(root / 'bin/pi') if (root / 'bin/pi').exists() else None),
        'theme': settings.get('theme'), 'defaultProvider': settings.get('defaultProvider'),
        'defaultModel': settings.get('defaultModel'), 'provider': provider,
        'baseUrl': safe_url(url) if url else None,
        'allowInsecureHttp': config.get('allowInsecureHttp', False),
        'packages': [p.get('source') if isinstance(p, dict) else p for p in packages],
        'credential_source': source,
        'credential_matches': key == payload['key'] if key and payload['key'] else None,
        'default_routes': default_routes(),
        'preferences': selected(settings, desired),
        'compaction': compaction_settings(settings, provider + '/' + model if model else None),
        'subagent_config': selected(subagent_config, payload.get('subagent_config', {})),
        'subagent_config_revision': hashlib.sha256(subagent_bytes).hexdigest(),
        'package_versions': {},
        'pi_version': None,
        'desired_endpoint': models(payload['url'], payload['key'], payload['timeout']) if payload['url'] and payload['key'] else {'status': 'not checked'},
    }
    # Inspect managed/npm metadata without launching pi in the read-only doctor.
    version_paths = [Path.home() / '.local/share/pi-node/current/lib/node_modules/@earendil-works/pi-coding-agent/package.json']
    marker = root / 'install/current-version'
    if marker.exists():
        release = marker.read_text().strip()
        if release and '/' not in release and release not in ('.', '..'):
            version_paths.insert(0, root / 'install/releases' / release / 'node_modules/@earendil-works/pi-coding-agent/package.json')
    executable = result['pi_path']
    if executable:
        version_paths.extend(parent / 'package.json' for parent in Path(executable).resolve().parents)
    for path in version_paths:
        try:
            metadata = json.loads(path.read_text())
            if metadata.get('name') == '@earendil-works/pi-coding-agent':
                result['pi_version'] = metadata['version']
                break
        except (OSError, ValueError, KeyError):
            pass
    for package in payload.get('package_names', ('pi-provider-litellm', 'pi-effort', 'pi-subagents', 'context-mode', 'pi-web-access', 'pi-goal-list-loop-audit')):
        metadata = root / 'npm/node_modules' / package / 'package.json'
        try:
            result['package_versions'][package] = json.loads(metadata.read_text())['version']
        except (OSError, ValueError, KeyError):
            result['package_versions'][package] = None
    # Test existing pi configuration independently; do not send the host key to
    # an arbitrary configured URL. Only the guest's own resolved credential.
    result['current_endpoint'] = models(url, key, payload['timeout']) if url and key else {'status': 'not checked'}
    return result


if __name__ == '__main__':
    try:
        print(json.dumps(inspect_guest(json.load(sys.stdin))))
    except Exception as exc:
        print(json.dumps({'error': type(exc).__name__}))
        sys.exit(1)
