"""Selected-model generation metadata and compaction policy regressions."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

import pytest

RECIPE = Path(__file__).resolve().parents[1] / 'harnesses/pi'
sys.path.insert(0, str(RECIPE))
import doctor
import guest_probe
from common import gateway
import guest_setup
from preferences import desired_preferences, effort_verified, THINKING_LEVELS
import test_pi_setup

MODEL = 'qwen4-35b-a3b-unsloth-iq4-xs-256k-eager'
KEY = 'litellm-namek/' + MODEL


@pytest.mark.parametrize('level', THINKING_LEVELS)
def test_all_concrete_pi_efforts(level):
    args = doctor.build_parser().parse_args(['--effort', level])
    desired = desired_preferences(doctor.BASELINE, 'litellm-namek', MODEL, args.effort)
    assert desired['defaultThinkingLevel'] == level
    assert desired['modelThinkingLevels'][KEY] == level
    assert desired['pi-effort']['modelEffort'][KEY] == level


@pytest.mark.parametrize('flag,value', [('--compaction-reserve', '-1'),
                                        ('--keep-recent-tokens', '1.2'),
                                        ('--keep-recent-tokens', str(2**53))])
def test_invalid_budget_rejected(flag, value):
    with pytest.raises(SystemExit):
        doctor.build_parser().parse_args([flag, value])


def test_optional_override_preserves_other_fields_and_models():
    with tempfile.TemporaryDirectory() as tmp:
        path, payload = test_pi_setup.PiSetupTests().fixture(Path(tmp))
        settings = json.loads(path.read_text())
        settings['compaction']['modelOverrides'] = {
            'other/model': {'reserveTokens': 4096}, KEY: {'keepRecentTokens': 18000},
        }
        path.write_text(json.dumps(settings))
        payload['settings_revision'] = hashlib.sha256(path.read_bytes()).hexdigest()
        payload['preferences'] = desired_preferences(
            doctor.BASELINE, 'litellm-namek', MODEL, 'high',
            compaction_override={'reserveTokens': 49152})
        with patch.object(guest_setup, 'execute', return_value='1.5.2\n'):
            assert guest_setup.apply(payload)['status'] == 'ok'
        updated = json.loads(path.read_text())
        assert updated['compaction']['reserveTokens'] == 32768
        assert updated['compaction']['modelOverrides'] == {
            'other/model': {'reserveTokens': 4096},
            KEY: {'keepRecentTokens': 18000, 'reserveTokens': 49152},
        }
        assert updated['pi-effort']['modelEffort'][KEY] == 'high'
        assert updated['litellm'] == settings['litellm']
        assert guest_probe.compaction_settings(updated, KEY)['effective'] == {
            'reserveTokens': 49152, 'keepRecentTokens': 18000,
        }
        # A subsequent setup without budget options leaves both overrides alone.
        payload['preferences'] = desired_preferences(doctor.BASELINE, 'litellm-namek', MODEL, 'high')
        payload['settings_revision'] = hashlib.sha256(path.read_bytes()).hexdigest()
        subagent = path.parent / 'extensions/subagent/config.json'
        payload['subagent_config_revision'] = hashlib.sha256(subagent.read_bytes()).hexdigest()
        with patch.object(guest_setup, 'execute', return_value='1.5.2\n'):
            assert guest_setup.apply(payload)['status'] == 'ok'
        assert json.loads(path.read_text())['compaction'] == updated['compaction']


def test_guest_probe_binds_override_to_inferred_provider_and_model():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / 'settings.json'
        path.write_text(json.dumps({'defaultProvider': 'litellm-namek', 'defaultModel': MODEL,
                                   'compaction': {'modelOverrides': {KEY: {'reserveTokens': 49152}}}}))
        payload = {'provider': None, 'model': None, 'preferences': doctor.BASELINE,
                   'compaction_override': {'reserveTokens': 49152},
                   'url': None, 'key': None, 'timeout': 1}
        before = json.dumps(payload, sort_keys=True)
        with patch.dict(guest_probe.os.environ, {'PI_CODING_AGENT_DIR': tmp}):
            result = guest_probe.inspect_guest(payload)
        assert json.dumps(payload, sort_keys=True) == before
        assert result['preferences']['compaction']['modelOverrides'][KEY]['reserveTokens'] == 49152
        assert result['compaction']['effective']['reserveTokens'] == 49152


def test_metadata_reports_limits_and_native_effort_not_invented_medium():
    info = {'max_input_tokens': 262144, 'max_output_tokens': 32768,
            'supports_reasoning': True, 'reasoning_effort_levels': ['none', 'low', 'high', 'xhigh']}
    entries = [{'model_name': MODEL, 'model_info': info},
               {'model_name': 'other', 'model_info': {'max_output_tokens': 1}, 'api_key': 'SECRET'}]
    reply = {'status': 'ok', 'data': {'data': entries}}
    with patch.object(gateway, 'gateway_json', return_value=reply):
        result = guest_probe.capabilities('http://host', 'SECRET', 1, MODEL)
    assert result['max_input_tokens'] == 262144
    assert result['max_output_tokens'] == 32768
    assert effort_verified(result, 'high')
    assert not effort_verified(result, 'medium')
    assert effort_verified(result, 'off')
    assert 'SECRET' not in json.dumps(result)
    entries.append({'model_name': MODEL, 'model_info': dict(info, max_output_tokens=16384)})
    with patch.object(gateway, 'gateway_json', return_value=reply):
        assert guest_probe.capabilities('http://host', 'SECRET', 1, MODEL)['max_output_tokens'] == 16384
    entries[-1]['model_info']['max_output_tokens'] = True
    with patch.object(gateway, 'gateway_json', return_value=reply):
        assert guest_probe.capabilities('http://host', 'SECRET', 1, MODEL)['max_output_tokens'] is None


def test_doctor_warns_about_insufficient_headroom():
    args = doctor.build_parser().parse_args([
        '--model', MODEL, '--effort', 'high', '--skip-guest',
        '--compaction-reserve', '16384', '--keep-recent-tokens', '20000',
    ])
    info = {'status': 'ok', 'model': MODEL, 'max_input_tokens': 262144,
            'max_output_tokens': 32768, 'supports_reasoning': True,
            'reasoning_effort_levels': ['none', 'low', 'high', 'xhigh']}
    with patch.object(doctor, 'query_aivm', return_value=None), \
         patch.object(doctor, 'query_stack', return_value=('http://host', 'SECRET')), \
         patch.object(doctor, 'capabilities', return_value=info):
        report, _, _ = doctor.collect(args)
    assert report['proposed_compaction']['reserveTokens'] == 16384
    assert report['model_capabilities']['max_output_tokens'] == 32768
    assert any('smaller than advertised max output' in w for w in report['warnings'])
    assert not any('does not confirm requested effort' in w for w in report['warnings'])
    assert 'SECRET' not in json.dumps(report)
