"""
Minimal client for the Zabbix 7 JSON-RPC API (api_jsonrpc.php), API token via Bearer header.
"""
import os

import requests
from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _


class ZabbixError(Exception):
    pass


class ZabbixClient:
    def __init__(self, url, token, verify=True, timeout=30):
        self.endpoint = url.rstrip('/') + '/api_jsonrpc.php'
        self.token = token
        self.verify = verify
        self.timeout = timeout

    @classmethod
    def from_settings(cls, timeout=None):
        from .models import ZabbixSettings, env_name, https_only
        settings = ZabbixSettings.load()
        if not settings.url:
            raise ZabbixError(_('Zabbix is not configured.'))
        try:  # re-check: the values could have been changed directly in the database
            https_only(settings.url)
            env_name(settings.token_env)
        except ValidationError as exc:
            raise ZabbixError(' '.join(exc.messages))
        token = os.environ.get(settings.token_env)
        if not token:
            raise ZabbixError(_('Environment variable %(name)s is not set.') % {'name': settings.token_env})
        return cls(settings.url, token, verify=settings.ca_bundle or settings.verify_tls,
                   timeout=timeout or settings.timeout)

    def call(self, method, params=None):
        headers = {'Content-Type': 'application/json-rpc'}
        if method != 'apiinfo.version':  # must be called without authentication
            headers['Authorization'] = f'Bearer {self.token}'
        payload = {'jsonrpc': '2.0', 'method': method, 'params': params if params is not None else {}, 'id': 1}
        try:
            # no retry (writes are not idempotent), no redirects (could point the token at another host)
            resp = requests.post(self.endpoint, json=payload, headers=headers, verify=self.verify,
                                 timeout=self.timeout, allow_redirects=False)
        except requests.RequestException as exc:
            raise ZabbixError(str(exc))
        if resp.is_redirect:
            raise ZabbixError(_('Redirect to %(location)s refused.') % {'location': resp.headers.get('Location', '?')})
        if resp.status_code >= 400:
            raise ZabbixError(f'HTTP {resp.status_code}: {resp.reason}')
        try:
            body = resp.json()
        except ValueError:
            raise ZabbixError(_('Response is not JSON (HTTP %(code)s)') % {'code': resp.status_code})
        if 'error' in body:
            error = body['error'] or {}
            raise ZabbixError(f"{error.get('message', '')} {error.get('data', '')}".strip())
        return body.get('result')

    def version(self):
        return self.call('apiinfo.version')
