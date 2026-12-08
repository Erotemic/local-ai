"""Shared stdlib-only gateway queries; safe to ship into an existing VM."""
import errno
import json
from pathlib import Path
import socket
import struct
import urllib.error
import urllib.request
from urllib.parse import urlsplit


def gateway_json(url, key, timeout, path, *, body=None, headers=None):
    parsed = urlsplit(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment:
        return {'status': 'invalid URL'}
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    base = url.rstrip('/')
    if base.endswith('/v1'):
        base = base[:-3]
    request_headers = {**(headers or {}), 'Authorization': 'Bearer ' + key}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        request_headers['Content-Type'] = 'application/json'
    request = urllib.request.Request(base + path, data=data, headers=request_headers)
    try:
        with opener.open(request, timeout=timeout) as response:
            data = json.loads(response.read(4 * 1024 * 1024))
        return {'status': 'ok', 'data': data}
    except urllib.error.HTTPError as exc:
        return {'status': 'HTTP ' + str(exc.code)}
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, socket.gaierror):
            detail = 'DNS resolution failed'
        elif isinstance(reason, TimeoutError):
            detail = 'connection timed out'
        else:
            detail = errno.errorcode.get(getattr(reason, 'errno', None), type(reason).__name__)
        return {'status': 'URLError', 'reason': detail}
    except Exception as exc:
        return {'status': type(exc).__name__}


def models(url, key, timeout):
    result = gateway_json(url, key, timeout, '/v1/models')
    if result['status'] != 'ok':
        return result
    try:
        return {'status': 'ok', 'models': [v['id'] for v in result['data']['data'] if isinstance(v.get('id'), str)]}
    except (KeyError, TypeError, AttributeError):
        return {'status': 'invalid model-list response'}


def capabilities(url, key, timeout, model):
    for path in ('/model/info', '/v1/model/info'):
        result = gateway_json(url, key, timeout, path)
        if result['status'] != 'ok':
            continue
        data = result['data']
        entries = data.get('data') if isinstance(data, dict) else None
        if not isinstance(entries, list):
            continue
        infos = []
        for entry in entries:
            if isinstance(entry, dict) and entry.get('model_name') == model:
                info = entry.get('model_info')
                infos.append(info if isinstance(info, dict) else {})
        if not infos:
            continue
        # Dynamic routing can expose several backers for an alias. Do not
        # advertise a capability as verified if it is missing from a backer.
        allowed = ('none', 'off', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max')
        per_route = []
        for info in infos:
            levels = info.get('reasoning_effort_levels')
            per_route.append(tuple(v for v in allowed if isinstance(levels, list) and v in levels))
        def limit(field):
            values = [info.get(field) for info in infos]
            if all(type(v) is int and v > 0 for v in values):
                return min(values)
            return None
        return {'status': 'ok', 'model': model,
                'reasoning_effort_levels': [v for v in allowed if all(v in row for row in per_route)],
                'supports_reasoning': all(info.get('supports_reasoning') is True for info in infos),
                'max_input_tokens': limit('max_input_tokens'),
                'max_output_tokens': limit('max_output_tokens')}
    return {'status': 'model metadata unavailable', 'model': model,
            'reasoning_effort_levels': [], 'max_input_tokens': None,
            'max_output_tokens': None}


def safe_url(value):
    try:
        p = urlsplit(value)
        if p.scheme not in ('http', 'https') or not p.hostname:
            return '(invalid URL)'
        host = '[' + p.hostname + ']' if ':' in p.hostname else p.hostname
        return p.scheme + '://' + host + (':' + str(p.port) if p.port else '') + p.path
    except (ValueError, TypeError):
        return '(invalid URL)'


def default_routes(path=Path('/proc/net/route')):
    """Read Linux IPv4 default routes without running guest commands."""
    routes = []
    try:
        for line in path.read_text().splitlines()[1:]:
            fields = line.split()
            if len(fields) < 8 or fields[1] != '00000000' or fields[7] != '00000000':
                continue
            flags = int(fields[3], 16)
            if flags & 3 != 3:
                continue
            gateway = socket.inet_ntoa(struct.pack('<I', int(fields[2], 16)))
            routes.append({'interface': fields[0], 'gateway': gateway, 'metric': int(fields[6])})
    except (OSError, ValueError):
        return None
    return sorted(routes, key=lambda row: row['metric'])



def count_tokens(url, key, timeout, model):
    """Optional Anthropic-protocol reachability probe; no completion requested."""
    result = gateway_json(url, key, timeout, '/v1/messages/count_tokens',
                          body={'model': model, 'messages': [{'role': 'user', 'content': 'Hi'}]},
                          headers={'anthropic-version': '2023-06-01'})
    if result['status'] != 'ok':
        return {'status': result['status']}
    data = result['data']
    count = data.get('input_tokens') if isinstance(data, dict) else None
    if type(count) is int and count >= 0:
        return {'status': 'ok', 'input_tokens': count}
    return {'status': 'invalid token-count response'}
