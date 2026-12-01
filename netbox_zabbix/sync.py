"""
NetBox -> Zabbix. NetBox leads for host groups, templates, connection type and the main interface.

fetch():   read all Zabbix hosts, create/refresh ZabbixHost rows, suggest links, compute the change preview.
           Never writes to Zabbix.
apply():   create/update the Zabbix hosts of the given rows.
assign():  link an existing Zabbix host to a NetBox object, adopting its current configuration as overrides.
disable_orphaned(): hosts whose NetBox object was deleted are disabled in Zabbix, never deleted.
"""
import ipaddress
import re
from collections import Counter
from datetime import datetime, timezone as dt_timezone

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from dcim.models import Device
from netbox.plugins import get_plugin_config
from virtualization.models import VirtualMachine

from .client import ZabbixClient, ZabbixError
from .custom_fields import CF_HOSTID
from .models import MACRO_RE, MonitoringProfile, SNMPProfile, ZabbixHost, ZabbixSettings

TYPE_CODES = {'agent': '1', 'snmp': '2', 'ipmi': '3', 'jmx': '4'}
CODE_TYPES = {v: k for k, v in TYPE_CODES.items()}
DEFAULT_PORTS = {'agent': 10050, 'snmp': 161, 'ipmi': 623, 'jmx': 12345}
HOST_OUTPUT = ['hostid', 'host', 'name', 'status', 'monitored_by', 'proxyid']
INTERFACE_OUTPUT = ['interfaceid', 'type', 'main', 'useip', 'ip', 'dns', 'port', 'details', 'available', 'error']
SEVERITIES = {0: gettext_lazy('Not classified'), 1: gettext_lazy('Information'), 2: gettext_lazy('Warning'),
              3: gettext_lazy('Average'), 4: gettext_lazy('High'), 5: gettext_lazy('Disaster')}
CATALOG_KEY = 'netbox_zabbix:catalog'
AVAILABILITY_KEY = 'netbox_zabbix:availability'
TARGETS = (('device', Device), ('virtual_machine', VirtualMachine))
TAG = 'netbox'  # value: date NetBox took the host over
MACRO = '{$NETBOX_URL}'  # link to the NetBox object, used by a global URL script in Zabbix


def error_text(exc):
    return '; '.join(getattr(exc, 'messages', None) or [str(exc)])


def field_of(obj):
    return 'device' if isinstance(obj, Device) else 'virtual_machine'


def ref(obj):
    return f'{field_of(obj)}:{obj.pk}'


SECRET_DETAILS = ('community', 'authpassphrase', 'privpassphrase')
MASK = '***'


def scrub(host):
    """Zabbix returns SNMP communities/passphrases in clear text. Only macros are kept (NetBox only ever sets
    macros); anything else is masked before it is stored in NetBox (SEC LOW-03)."""
    for iface in host.get('interfaces') or []:
        details = iface.get('details')
        if isinstance(details, dict):
            for key in SECRET_DETAILS:
                if details.get(key) and not re.fullmatch(MACRO_RE, details[key]):
                    details[key] = MASK
    return host


def host_get(client, **params):
    return [scrub(h) for h in client.call('host.get', {
        'output': HOST_OUTPUT, 'selectInterfaces': INTERFACE_OUTPUT, 'selectHostGroups': ['groupid'],
        'selectParentTemplates': ['templateid'], 'selectTags': ['tag', 'value'],
        'selectMacros': ['hostmacroid', 'macro', 'value'], **params}) or []]


def valid_ip(value):
    """Zabbix also accepts macros like {$HOST_IP} as interface address (SEC LOW-04)."""
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


# -- catalog and live status (cached) --------------------------------------------------------------
def catalog(client=None, refresh=False):
    """Host groups, templates and proxies by ID. Raises ZabbixError."""
    data = None if refresh else cache.get(CATALOG_KEY)
    if data is None:
        client = client or ZabbixClient.from_settings(timeout=10)
        data = {
            'groups': {g['groupid']: g['name'] for g in client.call('hostgroup.get', {'output': ['groupid', 'name']})},
            'templates': {t['templateid']: t['name'] for t in
                          client.call('template.get', {'output': ['templateid', 'name']})},
            'proxies': {p['proxyid']: p['name'] for p in client.call('proxy.get', {'output': ['proxyid', 'name']})},
        }
        cache.set(CATALOG_KEY, data, get_plugin_config('netbox_zabbix', 'catalog_cache_seconds'))
    return data


def safe_catalog():
    """Like catalog(), but never raises: forms and pages must work while Zabbix is unreachable."""
    try:
        return catalog()
    except ZabbixError as exc:
        return {'groups': {}, 'templates': {}, 'proxies': {}, 'error': str(exc)}


def names(ids, mapping):
    return ', '.join(sorted(mapping.get(str(i), f'#{i}') for i in ids or []))


def availability_of(host):
    """'online' | 'offline' | 'unknown' | 'disabled' from interface and active agent availability."""
    if str(host.get('status')) == '1':
        return 'disabled'
    values = [str(i.get('available')) for i in host.get('interfaces') or []]
    if str(host.get('active_available', '0')) != '0':
        values.append(str(host['active_available']))
    if '2' in values:
        return 'offline'
    if '1' in values:
        return 'online'
    return 'unknown'


def availability():
    """hostid -> availability for all hosts: one API call for every list page, cached briefly."""
    data = cache.get(AVAILABILITY_KEY)
    if data is None:
        try:
            hosts = ZabbixClient.from_settings(timeout=5).call('host.get', {
                'output': ['hostid', 'status', 'active_available'], 'selectInterfaces': ['available']})
            data = {h['hostid']: availability_of(h) for h in hosts}
        except ZabbixError:
            data = {}  # list pages must never fail because of Zabbix
        cache.set(AVAILABILITY_KEY, data, get_plugin_config('netbox_zabbix', 'status_cache_seconds'))
    return data


def live_status(hostid):
    """Host, interfaces and open problems for the Zabbix tab. Errors are returned, never raised."""
    key = f'netbox_zabbix:status:{hostid}'
    data = cache.get(key)
    if data is None:
        seconds = get_plugin_config('netbox_zabbix', 'status_cache_seconds')
        try:  # short timeout: the tab must not hang when Zabbix is unreachable
            client = ZabbixClient.from_settings(timeout=5)
            hosts = client.call('host.get', {
                'hostids': [hostid], 'output': ['hostid', 'host', 'name', 'status', 'maintenance_status',
                                                'active_available'],
                'selectInterfaces': ['type', 'main', 'ip', 'dns', 'port', 'available', 'error']})
            if not hosts:
                data = {'error': _('Host %(id)s not found in Zabbix.') % {'id': hostid}}
            else:
                problems = client.call('problem.get', {
                    'hostids': [hostid], 'output': ['eventid', 'name', 'severity', 'clock', 'acknowledged'],
                    'sortfield': ['eventid'], 'sortorder': 'DESC', 'limit': 50})
                for p in problems:
                    p['severity_label'] = str(SEVERITIES.get(int(p['severity']), p['severity']))
                    p['since'] = datetime.fromtimestamp(int(p['clock']), tz=dt_timezone.utc)
                for i in hosts[0].get('interfaces') or []:
                    i['type_label'] = {'1': 'Agent', '2': 'SNMP', '3': 'IPMI', '4': 'JMX'}.get(i['type'], i['type'])
                data = {'host': hosts[0], 'problems': problems, 'state': availability_of(hosts[0])}
        except ZabbixError as exc:
            data = {'error': str(exc)}
            seconds = 60  # also cache errors briefly - no 5 s wait on every view
        cache.set(key, data, seconds)
    return data


# -- desired state -------------------------------------------------------------------------------
def profiles():
    return list(MonitoringProfile.objects.prefetch_related('roles', 'platforms').select_related('snmp_profile')
                .order_by('-weight', 'name'))


def resolve_profile(obj, candidates=None):
    """Matching profile with the highest weight; a profile without roles and platforms matches everything."""
    for profile in profiles() if candidates is None else candidates:
        roles = {r.pk for r in profile.roles.all()}
        platforms = {p.pk for p in profile.platforms.all()}
        if (not roles or obj.role_id in roles) and (not platforms or obj.platform_id in platforms):
            return profile
    return None


def effective(link, candidates=None):
    """Profile values with the object's overrides on top. Raises ValidationError when incomplete."""
    profile = link.profile or resolve_profile(link.target, candidates)

    def pick(field):
        value = getattr(link, field)
        if value not in (None, '', []):
            return value
        return getattr(profile, field) if profile else None

    cfg = {field: pick(field) for field in ('groupids', 'templateids', 'interface_type', 'port', 'snmp_profile')}
    cfg['profile'] = profile
    cfg['proxyid'] = profile.proxyid if profile else ''
    if not cfg['groupids']:
        raise ValidationError(_('No host group: no monitoring profile matches and no groups are set.'))
    if not cfg['interface_type']:
        raise ValidationError(_('No connection type: no monitoring profile matches and none is set.'))
    if cfg['interface_type'] == 'snmp' and not cfg['snmp_profile']:
        raise ValidationError(_('SNMP needs an SNMP profile.'))
    return cfg


def primary_ip(obj):
    ip = obj.primary_ip4 or obj.primary_ip6
    return str(ip.address).split('/')[0] if ip else None


def ids(values):
    return sorted({str(v) for v in values or []}, key=lambda v: (len(v), v))


def today():
    return timezone.localdate().isoformat()


def object_link(obj):
    """Value of the host macro {$NETBOX_URL}. The Zabbix script appends {HOST.HOST}: harmless here, and with the
    global fallback macro (<netbox>/search/?q=) it searches foreign hosts by name."""
    base = ZabbixSettings.load().netbox_url
    return f"{base.rstrip('/')}{obj.get_absolute_url()}?zabbix=" if base else None


def desired(link, candidates=None):
    obj = link.target
    cfg = effective(link, candidates)
    spec = {'name': obj.name, 'status': '0' if obj.status == 'active' else '1',
            'groups': ids(cfg['groupids']), 'templates': ids(cfg['templateids'])}
    url = object_link(obj)
    if url:
        spec['link'] = url
    if cfg['proxyid']:
        spec['proxyid'] = str(cfg['proxyid'])
    kind = cfg['interface_type']
    if kind != 'agent_active':
        ip = primary_ip(obj)
        if not ip:
            raise ValidationError(_('No primary IP address.'))
        interface = {'type': TYPE_CODES[kind], 'ip': ip, 'port': str(cfg['port'] or DEFAULT_PORTS[kind])}
        if kind == 'snmp':
            interface['details'] = cfg['snmp_profile'].details()
        spec['interface'] = interface
    return spec


def main_interface(data, type_code=None):
    for iface in data.get('interfaces') or []:
        if str(iface.get('main')) == '1' and (type_code is None or str(iface.get('type')) == type_code):
            return iface
    return None


def current(data, type_code=None):
    spec = {'name': data.get('name', ''), 'status': str(data.get('status', '0')),
            'groups': ids(g['groupid'] for g in data.get('hostgroups') or []),
            'templates': ids(t['templateid'] for t in data.get('parentTemplates') or [])}
    if str(data.get('monitored_by')) == '1':
        spec['proxyid'] = str(data.get('proxyid'))
    spec['tag'] = next((t.get('value') for t in data.get('tags') or [] if t.get('tag') == TAG), None)
    macro = next((m for m in data.get('macros') or [] if m.get('macro') == MACRO), None)
    if macro:
        spec['link'], spec['macroid'] = macro.get('value'), macro.get('hostmacroid')
    iface = main_interface(data, type_code)
    if iface:
        spec['interface'] = {'type': str(iface['type']), 'ip': iface.get('ip', ''), 'port': str(iface.get('port', '')),
                             'details': iface.get('details') or {}}
    return spec


def interface_diff(want, have):
    """Keys of the wanted interface that differ (details: only the keys NetBox sets)."""
    out = {k: want[k] for k in ('ip', 'port') if want[k] != have.get(k)}
    if 'details' in want:
        if any(str(have.get('details', {}).get(k, '')) != v for k, v in want['details'].items()):
            out['details'] = want['details']
    return out


def diff(want, have, cat):
    """Human-readable change list (empty = in sync)."""
    out = []
    if want['name'] != have['name']:
        out.append(_('Visible name: %(old)s → %(new)s') % {'old': have['name'] or '—', 'new': want['name']})
    if want['status'] != have['status']:
        out.append(_('Disable monitoring') if want['status'] == '1' else _('Enable monitoring'))
    for key, label in (('groups', _('Host groups')), ('templates', _('Templates'))):
        mapping = cat.get(key, {})
        added, removed = set(want[key]) - set(have[key]), set(have[key]) - set(want[key])
        if added:
            out.append(f"{label} + {names(added, mapping)}")
        if removed:
            out.append(f"{label} − {names(removed, mapping)}")
    if 'proxyid' in want and want['proxyid'] != have.get('proxyid'):
        out.append(_('Proxy: %(name)s') % {'name': cat.get('proxies', {}).get(want['proxyid'], want['proxyid'])})
    if have.get('tag') is None:
        out.append(_('Set tag %(tag)s: %(date)s') % {'tag': TAG, 'date': today()})
    if 'link' in want and want['link'] != have.get('link'):
        out.append(_('Set NetBox link'))
    if 'interface' in want:
        wi, hi = want['interface'], have.get('interface')
        kind = CODE_TYPES[wi['type']].upper()
        if not hi:
            out.append(_('Add %(type)s interface %(ip)s:%(port)s') % {'type': kind, 'ip': wi['ip'], 'port': wi['port']})
        else:
            changed = interface_diff(wi, hi)
            if 'ip' in changed or 'port' in changed:
                out.append(_('%(type)s interface: %(old)s → %(new)s') % {
                    'type': kind, 'old': f"{hi.get('ip')}:{hi.get('port')}", 'new': f"{wi['ip']}:{wi['port']}"})
            if 'details' in changed:
                out.append(_('SNMP settings'))
    return out


def evaluate(link, cat, candidates=None, blocked=frozenset()):
    """Compute state and change preview of a row with a NetBox object. Rows without a Zabbix host whose
    object is no longer eligible (and that carry no overrides) are removed."""
    try:
        want = desired(link, candidates)
    except ValidationError as exc:
        if not link.hostid and not link.has_overrides:
            link.delete()
            return None
        link.state, link.message, link.changes = 'error', error_text(exc)[:500], []
        link.save()
        return link
    link.message = ''
    if not link.hostid:
        if want['status'] == '1' and not link.has_overrides:  # never create hosts for inactive objects
            link.delete()
            return None
        link.state, link.changes = 'new', [_('Create host %(name)s') % {'name': want['name']}]
        if ref(link.target) in blocked:
            link.message = _('A Zabbix host with the same name or IP exists: assign it on the orphans page '
                             'instead of creating a new host.')
    else:
        link.changes = diff(want, current(link.data, want.get('interface', {}).get('type')), cat)
        link.state = 'pending' if link.changes else 'ok'
    link.save()
    return link


# -- NetBox writes -------------------------------------------------------------------------------
def set_cf(obj, value):
    """Visible copy of the host ID. Changelog: web request or the job's changelog_context."""
    if obj.custom_field_data.get(CF_HOSTID) == value:
        return
    obj.snapshot()
    obj.custom_field_data[CF_HOSTID] = value
    obj.save()


def may_change(user, obj):
    return type(obj).objects.restrict(user, 'change').filter(pk=obj.pk).exists()


# -- fetch ---------------------------------------------------------------------------------------
def fetch(client, logger):
    hosts = {h['hostid']: h for h in host_get(client)}
    cat = catalog(client, refresh=True)
    now, counts = timezone.now(), Counter()
    seen = set()
    for row in ZabbixHost.objects.select_related('device', 'virtual_machine'):
        if not row.hostid:
            if row.target is None:
                row.delete()
            continue
        host = hosts.get(row.hostid)
        if host is None:  # deleted in Zabbix
            if row.target is None:
                row.delete()
            else:
                set_cf(row.target, None)
                row.hostid, row.data, row.managed, row.synced = None, {}, False, False
                row.save()
                logger.warning(f'{row.target}: host was deleted in Zabbix')
            counts['gone'] += 1
            continue
        seen.add(row.hostid)
        row.data, row.name, row.last_seen = host, host['host'], now
        row.save()
    for hostid, host in hosts.items():
        if hostid not in seen:
            ZabbixHost.objects.create(hostid=hostid, name=host['host'], data=host, last_seen=now, state='orphan')
            counts['new in Zabbix'] += 1

    candidates = profiles()
    for field, model in TARGETS:
        qs = model.objects.filter(status='active', zabbix_host__isnull=True).filter(
            Q(primary_ip4__isnull=False) | Q(primary_ip6__isnull=False))
        for obj in qs:
            if resolve_profile(obj, candidates):
                ZabbixHost.objects.create(**{field: obj}, name=obj.name, state='new')
                counts['new in NetBox'] += 1

    blocked = suggest()
    for row in ZabbixHost.objects.filter(Q(device__isnull=False) | Q(virtual_machine__isnull=False)).select_related(
            'device__primary_ip4', 'device__primary_ip6', 'virtual_machine__primary_ip4',
            'virtual_machine__primary_ip6', 'profile', 'snmp_profile'):
        if evaluate(row, cat, candidates, blocked) is not None:
            counts[row.state] += 1
    return counts


def suggest():
    """Suggest a NetBox object for each open orphan (unique name, else unique primary IP). Returns the refs of
    suggested objects: creating a second host for them must wait until the user decided."""
    linked = {f: set(ZabbixHost.objects.filter(hostid__isnull=False, **{f'{f}__isnull': False})
                     .values_list(f'{f}_id', flat=True)) for f, _m in TARGETS}
    blocked = set()
    for row in ZabbixHost.objects.filter(device__isnull=True, virtual_machine__isnull=True, hostid__isnull=False):
        match = None if row.ignored else _match(row, linked)
        row.suggested_device = match if isinstance(match, Device) else None
        row.suggested_vm = match if isinstance(match, VirtualMachine) else None
        if match is not None:
            blocked.add(ref(match))
        if row.managed and str(row.data.get('status')) == '1':
            row.state = 'disabled'
        else:
            row.state = 'suggested' if match is not None else 'orphan'
        row.save()
    return blocked


def name_keys(name):
    """Comparison keys of a host name: lower case without separators ('Zabbix server' == 'zabbix-server'),
    plus the first label of an FQDN ('srv01.example.com' == 'srv01')."""
    name = (name or '').lower()
    keys = {re.sub(r'[^a-z0-9]', '', name)}
    if not valid_ip(name):
        keys.add(re.sub(r'[^a-z0-9]', '', name.split('.')[0]))
    return keys - {''}


def name_matches(qs, names):
    """PKs of the objects in qs whose name matches one of names (see name_keys)."""
    keys = set().union(*(name_keys(n) for n in names))
    # ponytail: scans all names per call (O(n)); fine for thousands of objects, use a stored key column beyond
    return [pk for pk, name in qs.values_list('pk', 'name') if keys & name_keys(name)]


def _match(row, linked):
    host_names = {row.data.get('host', ''), row.data.get('name', '')} - {''}
    ips = {i.get('ip') for i in row.data.get('interfaces') or [] if valid_ip(i.get('ip') or '')}
    for by_name in (True, False):
        found = []
        for field, model in TARGETS:
            qs = model.objects.exclude(pk__in=linked[field])
            if by_name:
                qs = qs.filter(pk__in=name_matches(qs, host_names))
            else:
                q = Q()
                for ip in ips:
                    q |= Q(primary_ip4__address__net_host=ip) | Q(primary_ip6__address__net_host=ip)
                qs = qs.filter(q) if q else qs.none()
            found += [o for o in qs[:2] if ref(o) not in row.rejected]
        if len(found) == 1:
            return found[0]
        if found:
            return None  # ambiguous: no suggestion
    return None


# -- apply ---------------------------------------------------------------------------------------
def technical_name(name):
    """Zabbix host names allow alphanumerics, spaces, dots, dashes and underscores."""
    return re.sub(r'[^0-9A-Za-z._ -]', '_', name)[:128] or 'host'


def interface_params(spec):
    params = {'type': int(spec['type']), 'main': 1, 'useip': 1, 'ip': spec['ip'], 'dns': '', 'port': spec['port']}
    if 'details' in spec:
        params['details'] = spec['details']
    return params


def create(client, want):
    params = {'host': technical_name(want['name']), 'name': want['name'], 'status': int(want['status']),
              'groups': [{'groupid': g} for g in want['groups']],
              'templates': [{'templateid': t} for t in want['templates']]}
    if 'proxyid' in want:
        params.update(monitored_by=1, proxyid=want['proxyid'])
    if 'interface' in want:
        params['interfaces'] = [interface_params(want['interface'])]
    params['tags'] = [{'tag': TAG, 'value': today()}]
    if 'link' in want:
        params['macros'] = [{'macro': MACRO, 'value': want['link']}]
    return client.call('host.create', params)['hostids'][0]


def update(client, link, want):
    """Only what differs. The technical host name is never changed (active agents rely on it). Templates are
    replaced: removed ones are unlinked, not cleared, so collected data stays."""
    have = current(link.data, want.get('interface', {}).get('type'))
    # interface first: Zabbix refuses to link e.g. an SNMP template to a host without SNMP interface
    if 'interface' in want:
        iface = main_interface(link.data, want['interface']['type'])
        if iface is None:  # main interface of this type missing: add it, existing interfaces stay
            client.call('hostinterface.create', {'hostid': link.hostid, **interface_params(want['interface'])})
        else:
            changed = interface_diff(want['interface'], current(link.data, want['interface']['type'])['interface'])
            if changed:  # update in place: items keep referring to the interface
                client.call('hostinterface.update', {'interfaceid': iface['interfaceid'], 'useip': 1, **changed})
    params = {}
    if want['name'] != have['name']:
        params['name'] = want['name']
    if want['status'] != have['status']:
        params['status'] = int(want['status'])
    if want['groups'] != have['groups']:
        params['groups'] = [{'groupid': g} for g in want['groups']]
    if want['templates'] != have['templates']:
        params['templates'] = [{'templateid': t} for t in want['templates']]
    if 'proxyid' in want and want['proxyid'] != have.get('proxyid'):
        params.update(monitored_by=1, proxyid=want['proxyid'])
    if have.get('tag') is None:  # 'tags' replaces the whole list: keep the host's other tags
        params['tags'] = [{'tag': t['tag'], 'value': t.get('value', '')} for t in link.data.get('tags') or []] \
            + [{'tag': TAG, 'value': today()}]
    if params:
        client.call('host.update', {'hostid': link.hostid, **params})
    if 'link' in want and want['link'] != have.get('link'):  # single macro: host.update 'macros' replaces all
        if have.get('macroid'):
            client.call('usermacro.update', {'hostmacroid': have['macroid'], 'value': want['link']})
        else:
            client.call('usermacro.create', {'hostid': link.hostid, 'macro': MACRO, 'value': want['link']})


def apply(links, client, logger, user=None):
    """Write the given rows to Zabbix. user=None: daily run (only trusted rows are passed in)."""
    cat = catalog(client)
    candidates = profiles()
    counts = Counter()
    waiting = suggest_refs()
    for link in links:
        target = link.target
        if link.ignored or target is None:
            counts['skipped'] += 1
            continue
        if user is not None and not may_change(user, target):
            link.state, link.message = 'error', _('You are not allowed to change %(obj)s.') % {'obj': target}
            link.save()
            counts['error'] += 1
            continue
        try:
            want = desired(link, candidates)
            if link.hostid:
                fresh = host_get(client, hostids=[link.hostid])
                if not fresh:
                    raise ZabbixError(_('Host %(id)s not found in Zabbix.') % {'id': link.hostid})
                link.data = fresh[0]
                update(client, link, want)
                counts['updated'] += 1
            else:
                if ref(target) in waiting:
                    counts['skipped'] += 1
                    continue
                link.hostid = create(client, want)
                set_cf(target, int(link.hostid))
                counts['created'] += 1
            link.managed = link.synced = True
            link.data = host_get(client, hostids=[link.hostid])[0]
            link.name, link.last_seen = link.data['host'], timezone.now()
            evaluate(link, cat, candidates)
        except (ZabbixError, ValidationError) as exc:
            link.state, link.message = 'error', error_text(exc)[:500]
            link.save()
            logger.error(f'{target}: {link.message}')
            counts['error'] += 1
    return counts


def suggest_refs():
    return {ref(r.suggestion) for r in ZabbixHost.objects.filter(
        Q(suggested_device__isnull=False) | Q(suggested_vm__isnull=False), ignored=False)}


def daily_links():
    """Rows the daily run may update without permission checks: written once by a manual sync."""
    return ZabbixHost.objects.filter(synced=True, ignored=False, hostid__isnull=False, state='pending').filter(
        Q(device__isnull=False) | Q(virtual_machine__isnull=False))


def disable_orphaned(client, logger):
    """Hosts whose NetBox object was deleted: disable, never delete."""
    count = 0
    for link in ZabbixHost.objects.filter(device__isnull=True, virtual_machine__isnull=True, managed=True,
                                          hostid__isnull=False):
        if str(link.data.get('status')) == '0':
            try:
                client.call('host.update', {'hostid': link.hostid, 'status': 1})
            except ZabbixError as exc:
                logger.error(f'{link.name}: {exc}')
                continue
            link.data['status'] = '1'
            count += 1
            logger.info(f'{link.name}: disabled (NetBox object deleted)')
        link.state = 'disabled'
        link.save()
    return count


# -- assign --------------------------------------------------------------------------------------
def matching_snmp_profile(details):
    for profile in SNMPProfile.objects.all():
        if all(str(details.get(k, '')) == v for k, v in profile.details().items()):
            return profile
    return None


def assign(link, target):
    """Link a Zabbix host without NetBox object to target. Its current groups, templates and interface become
    the object's overrides, so the first sync only changes what NetBox really manages differently."""
    if not link.hostid or link.target is not None:
        raise ValidationError(_('This Zabbix host is already linked.'))
    field = field_of(target)
    existing = ZabbixHost.objects.filter(**{field: target}).first()
    if existing is not None:
        if existing.hostid:
            raise ValidationError(_('%(obj)s is already linked to Zabbix host %(host)s.') % {
                'obj': target, 'host': existing.name})
        existing.delete()  # planned (not yet created) host: replaced by the existing one
    data = link.data
    setattr(link, field, target)
    link.groupids = ids(g['groupid'] for g in data.get('hostgroups') or [])
    link.templateids = ids(t['templateid'] for t in data.get('parentTemplates') or [])
    iface = next((main_interface(data, code) for code in ('1', '2', '3', '4') if main_interface(data, code)), None)
    # no interface: active agent only if the host monitors something; an empty host takes the profile's
    # connection type, like its empty template list does (else: SNMP templates without SNMP interface)
    link.interface_type = CODE_TYPES[str(iface['type'])] if iface else ('agent_active' if link.templateids else '')
    link.port = int(iface['port']) if iface and str(iface.get('port', '')).isdigit() else None
    link.snmp_profile = matching_snmp_profile(iface.get('details') or {}) if iface and str(iface['type']) == '2' \
        else None
    link.suggested_device = link.suggested_vm = None
    # managed only after the first manual sync (with permission checks): otherwise assigning any Zabbix host and
    # deleting the NetBox object would let the daily run disable it (SEC MEDIUM-02)
    link.managed, link.synced, link.ignored = False, False, False
    link.save()
    set_cf(target, int(link.hostid))
    return evaluate(link, safe_catalog())


def reject_suggestion(link):
    if link.suggestion is not None:
        link.rejected = sorted(set(link.rejected) | {ref(link.suggestion)})
    link.suggested_device = link.suggested_vm = None
    link.state = 'orphan'
    link.save()


def config_row(target):
    """Row holding the overrides of a NetBox object (created on first edit)."""
    field = field_of(target)
    row = ZabbixHost.objects.filter(**{field: target}).first()
    return row or ZabbixHost(**{field: target}, name=target.name, state='new')
