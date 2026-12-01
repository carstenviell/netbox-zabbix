import copy
import logging
from unittest import mock

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from dcim.models import Device, DeviceRole, DeviceType, Interface, Manufacturer, Platform, Site
from ipam.models import IPAddress
from users.models import User
from virtualization.models import VirtualMachine

from .client import ZabbixClient, ZabbixError
from .custom_fields import CF_HOSTID, ensure_custom_fields
from .jobs import changelog_context
from .models import MonitoringProfile, SNMPProfile, ZabbixHost, ZabbixSettings
from .sync import (AVAILABILITY_KEY, CATALOG_KEY, apply, assign, availability_of, catalog, daily_links, desired,
                   disable_orphaned, fetch, reject_suggestion, resolve_profile, technical_name, today)

LOG = logging.getLogger('netbox_zabbix.tests')


def zhost(hostid, host, ip, groups=('2',), templates=('10001',), status='0', itype='1', port='10050', details=None,
          name=None, tags=(), macros=()):
    return {'hostid': hostid, 'host': host, 'name': name or host, 'status': status, 'monitored_by': '0',
            'proxyid': '0', 'hostgroups': [{'groupid': g} for g in groups], 'tags': list(tags), 'macros': list(macros),
            'parentTemplates': [{'templateid': t} for t in templates],
            'interfaces': [{'interfaceid': hostid + '1', 'type': itype, 'main': '1', 'useip': '1', 'ip': ip, 'dns': '',
                            'port': port, 'details': details or [], 'available': '1', 'error': ''}]}


class FakeClient:
    """Tiny in-memory Zabbix: enough of the API for the sync."""
    def __init__(self, hosts=()):
        self.hosts = {h['hostid']: copy.deepcopy(h) for h in hosts}
        self.calls = []
        self.next_id = 500

    def methods(self):
        return [m for m, _p in self.calls]

    def call(self, method, params=None):
        params = params or {}
        self.calls.append((method, copy.deepcopy(params)))
        if method == 'host.get':
            hosts = [h for h in self.hosts.values() if 'hostids' not in params or h['hostid'] in params['hostids']]
            return copy.deepcopy(hosts)
        if method == 'hostgroup.get':
            return [{'groupid': '2', 'name': 'Linux servers'}, {'groupid': '5', 'name': 'Switches'}]
        if method == 'template.get':
            return [{'templateid': '10001', 'name': 'Linux by Zabbix agent'},
                    {'templateid': '10002', 'name': 'Cisco IOS by SNMP'}]
        if method == 'proxy.get':
            return [{'proxyid': '7', 'name': 'proxy-dmz'}]
        if method == 'problem.get':
            return [{'eventid': '9', 'name': 'High CPU', 'severity': '4', 'clock': '1700000000', 'acknowledged': '0'}]
        if method == 'host.create':
            hostid = str(self.next_id)
            self.next_id += 1
            self.hosts[hostid] = {
                'hostid': hostid, 'host': params['host'], 'name': params['name'], 'status': str(params['status']),
                'monitored_by': str(params.get('monitored_by', 0)), 'proxyid': params.get('proxyid', '0'),
                'hostgroups': params['groups'], 'parentTemplates': params['templates'],
                'tags': params.get('tags', []),
                'macros': [{**m, 'hostmacroid': hostid + '7'} for m in params.get('macros', [])],
                'interfaces': [{**i, 'interfaceid': hostid + '1', 'type': str(i['type']), 'main': '1',
                                'port': str(i['port']), 'available': '1'} for i in params.get('interfaces', [])]}
            return {'hostids': [hostid]}
        if method == 'host.update':
            host = self.hosts[params['hostid']]
            if {'templateid': '10002'} in params.get('templates', []) and \
                    not any(str(i['type']) == '2' for i in host['interfaces']):
                raise ZabbixError('a host interface of type "SNMP" is required')
            for key, target in (('name', 'name'), ('groups', 'hostgroups'), ('templates', 'parentTemplates'),
                                ('tags', 'tags')):
                if key in params:
                    host[target] = params[key]
            if 'status' in params:
                host['status'] = str(params['status'])
            return {'hostids': [params['hostid']]}
        if method == 'usermacro.create':
            self.hosts[params['hostid']]['macros'].append({**params, 'hostmacroid': params['hostid'] + '8'})
            return {'hostmacroids': [params['hostid'] + '8']}
        if method == 'usermacro.update':
            for host in self.hosts.values():
                for macro in host['macros']:
                    if macro['hostmacroid'] == params['hostmacroid']:
                        macro['value'] = params['value']
            return {'hostmacroids': [params['hostmacroid']]}
        if method == 'hostinterface.update':
            for host in self.hosts.values():
                for iface in host['interfaces']:
                    if iface['interfaceid'] == params['interfaceid']:
                        iface.update({k: v for k, v in params.items() if k != 'interfaceid'})
            return {'interfaceids': [params['interfaceid']]}
        if method == 'hostinterface.create':
            host = self.hosts[params['hostid']]
            host['interfaces'].append({**params, 'interfaceid': params['hostid'] + '9', 'type': str(params['type']),
                                       'main': '1', 'port': str(params['port'])})
            return {'interfaceids': [params['hostid'] + '9']}
        raise ZabbixError(f'unexpected {method}')


def grant(user, model, actions, constraints=None):
    """NetBox evaluates permissions via ObjectPermission only."""
    from django.contrib.contenttypes.models import ContentType
    from users.models import ObjectPermission
    perm = ObjectPermission.objects.create(name=f'test {model.__name__} {actions}', actions=actions,
                                           constraints=constraints)
    perm.object_types.add(ContentType.objects.get_for_model(model))
    perm.users.add(user)


class Base(TestCase):
    def setUp(self):
        cache.delete_many([CATALOG_KEY, AVAILABILITY_KEY])
        ensure_custom_fields()
        site = Site.objects.create(name='S1', slug='s1')
        dtype = DeviceType.objects.create(manufacturer=Manufacturer.objects.create(name='M', slug='m'),
                                          model='T', slug='t')
        self.server_role = DeviceRole.objects.create(name='Server', slug='server')
        self.switch_role = DeviceRole.objects.create(name='Switch', slug='switch')
        self.linux = Platform.objects.create(name='Linux', slug='linux')
        self.dev = self.device('srv01', '10.0.0.1/24', site, dtype, self.server_role, self.linux)
        self.sw = self.device('sw01', '10.0.0.2/24', site, dtype, self.switch_role)
        self.snmp = SNMPProfile.objects.create(name='v2', version=2, community='{$SNMP_COMMUNITY}')
        self.default = MonitoringProfile.objects.create(name='Servers', groupids=['2'], templateids=['10001'])
        self.switches = MonitoringProfile.objects.create(name='Switches', weight=200, groupids=['5'],
                                                         templateids=['10002'], interface_type='snmp',
                                                         snmp_profile=self.snmp)
        self.switches.roles.add(self.switch_role)

    def device(self, name, ip, site, dtype, role, platform=None):
        dev = Device.objects.create(name=name, site=site, device_type=dtype, role=role, platform=platform)
        iface = Interface.objects.create(device=dev, name='eth0', type='1000base-t')
        dev.primary_ip4 = IPAddress.objects.create(address=ip, assigned_object=iface)
        dev.save()
        return dev

    def fetch(self, client):
        with changelog_context(None):
            return fetch(client, LOG)

    def row(self, obj):
        return ZabbixHost.objects.get(**{'device' if isinstance(obj, Device) else 'virtual_machine': obj})


class ModelTests(Base):
    def test_snmp_secret_must_be_macro(self):
        profile = SNMPProfile(name='x', version=2, community='public')
        with self.assertRaises(ValidationError):
            profile.full_clean()
        SNMPProfile(name='y', version=2, community='{$SNMP_COMMUNITY:"core"}').full_clean()

    def test_snmpv3_requires_passphrases(self):
        profile = SNMPProfile(name='v3', version=3, security_name='zbx', security_level=2,
                              auth_passphrase='{$AUTH}')
        with self.assertRaises(ValidationError):
            profile.full_clean()
        profile.priv_passphrase = '{$PRIV}'
        profile.full_clean()
        self.assertEqual(profile.details()['securitylevel'], '2')
        self.assertEqual(profile.details()['privpassphrase'], '{$PRIV}')

    def test_profile_resolution_by_role_and_weight(self):
        self.assertEqual(resolve_profile(self.dev), self.default)
        self.assertEqual(resolve_profile(self.sw), self.switches)

    def test_url_allows_internal_hosts_but_only_https(self):
        from .models import https_only
        https_only('https://zabbix')
        https_only('https://zbx-web:8443/zabbix')
        for bad in ('http://zabbix.example', 'https://', 'ftp://x', 'https://x?y=1'):
            with self.assertRaises(ValidationError, msg=bad):
                https_only(bad)

    def test_technical_name(self):
        self.assertEqual(technical_name('Büro/Drucker 1'), 'B_ro_Drucker 1')


class DesiredTests(Base):
    def test_agent_host(self):
        spec = desired(ZabbixHost(device=self.dev))
        self.assertEqual(spec['groups'], ['2'])
        self.assertEqual(spec['interface'], {'type': '1', 'ip': '10.0.0.1', 'port': '10050'})
        self.assertEqual(spec['status'], '0')

    def test_snmp_host_and_overrides(self):
        spec = desired(ZabbixHost(device=self.sw))
        self.assertEqual(spec['interface']['type'], '2')
        self.assertEqual(spec['interface']['details']['community'], '{$SNMP_COMMUNITY}')
        spec = desired(ZabbixHost(device=self.sw, interface_type='agent_active', groupids=['2', '5'], port=1))
        self.assertNotIn('interface', spec)
        self.assertEqual(spec['groups'], ['2', '5'])

    def test_inactive_object_is_disabled(self):
        self.dev.status = 'offline'
        self.assertEqual(desired(ZabbixHost(device=self.dev))['status'], '1')

    def test_no_profile(self):
        self.default.delete()
        with self.assertRaises(ValidationError):
            desired(ZabbixHost(device=self.dev))


class SyncTests(Base):
    def test_fetch_creates_new_rows_orphans_and_suggestions(self):
        client = FakeClient([zhost('10', 'SW01', '10.9.9.9', groups=('5',)), zhost('11', 'printer', '10.0.0.50')])
        self.fetch(client)
        self.assertEqual(self.row(self.dev).state, 'new')
        self.assertEqual(self.row(self.sw).state, 'new')
        self.assertIn('assign', self.row(self.sw).message)  # a matching Zabbix host exists
        orphan = ZabbixHost.objects.get(hostid='10')
        self.assertEqual((orphan.state, orphan.suggested_device), ('suggested', self.sw))
        self.assertEqual(ZabbixHost.objects.get(hostid='11').state, 'orphan')
        self.assertNotIn('host.create', client.methods())  # fetch never writes

    def test_suggestion_by_normalized_name(self):
        zbx = self.device('zabbix-server', '10.0.0.9/24', self.dev.site, self.dev.device_type, self.server_role)
        self.fetch(FakeClient([zhost('13', 'Zabbix server', '127.0.0.1'), zhost('14', 'SRV01.example.com', '127.0.0.2')]))
        self.assertEqual(ZabbixHost.objects.get(hostid='13').suggested_device, zbx)
        self.assertEqual(ZabbixHost.objects.get(hostid='14').suggested_device, self.dev)

    def test_normalized_name_ambiguous_gives_no_suggestion(self):
        self.device('Zabbix_Server', '10.0.0.8/24', self.dev.site, self.dev.device_type, self.server_role)
        self.device('zabbix-server', '10.0.0.9/24', self.dev.site, self.dev.device_type, self.server_role)
        self.fetch(FakeClient([zhost('13', 'Zabbix server', '127.0.0.1')]))
        self.assertIsNone(ZabbixHost.objects.get(hostid='13').suggested_device)

    def test_suggestion_by_ip_and_reject(self):
        self.fetch(FakeClient([zhost('12', 'other-name', '10.0.0.1')]))
        orphan = ZabbixHost.objects.get(hostid='12')
        self.assertEqual(orphan.suggested_device, self.dev)
        reject_suggestion(orphan)
        self.fetch(FakeClient([zhost('12', 'other-name', '10.0.0.1')]))
        self.assertIsNone(ZabbixHost.objects.get(hostid='12').suggested_device)

    def test_apply_creates_host_and_sets_custom_field(self):
        client = FakeClient()
        self.fetch(client)
        row = self.row(self.sw)
        with changelog_context(None):
            counts = apply([row], client, LOG)
        self.assertEqual(counts['created'], 1)
        params = dict(client.calls)['host.create']
        self.assertEqual(params['groups'], [{'groupid': '5'}])
        self.assertEqual(params['interfaces'][0]['details']['community'], '{$SNMP_COMMUNITY}')
        row.refresh_from_db()
        self.sw.refresh_from_db()
        self.assertEqual((row.state, row.synced, row.managed), ('ok', True, True))
        self.assertEqual(self.sw.custom_field_data[CF_HOSTID], int(row.hostid))
        self.assertEqual(params['tags'], [{'tag': 'netbox', 'value': today()}])
        self.assertNotIn('macros', params)  # no NetBox URL configured: no link

    def test_update_only_changes_and_interface_in_place(self):
        client = FakeClient([zhost('20', 'srv01', '10.0.0.99', templates=())])
        self.fetch(client)
        assign(ZabbixHost.objects.get(hostid='20'), self.dev)
        row = self.row(self.dev)
        row.templateids = None  # back to the profile: template 10001 is added
        row.save()
        self.fetch(client)
        row.refresh_from_db()
        self.assertEqual(row.state, 'pending')
        self.assertTrue(any('Linux by Zabbix agent' in c for c in row.changes), row.changes)
        with changelog_context(None):
            apply([row], client, LOG)
        updates = [p for m, p in client.calls if m == 'host.update']
        self.assertEqual(updates, [{'hostid': '20', 'templates': [{'templateid': '10001'}],
                                    'tags': [{'tag': 'netbox', 'value': today()}]}])
        self.assertIn(('hostinterface.update', {'interfaceid': '201', 'useip': 1, 'ip': '10.0.0.1'}), client.calls)
        self.assertNotIn('hostinterface.create', client.methods())
        row.refresh_from_db()
        self.assertEqual(row.state, 'ok')

    def test_assign_adopts_zabbix_configuration(self):
        details = {'version': '2', 'bulk': '1', 'community': '{$SNMP_COMMUNITY}', 'max_repetitions': '10'}
        client = FakeClient([zhost('30', 'core-switch', '10.0.0.2', groups=('5', '2'), templates=('10002',),
                                   itype='2', port='161', details=details, name='sw01')])
        self.fetch(client)
        row = assign(ZabbixHost.objects.get(hostid='30'), self.sw)
        self.assertEqual((row.groupids, row.interface_type, row.snmp_profile), (['2', '5'], 'snmp', self.snmp))
        # first sync only adds the origin tag (date of takeover)
        self.assertEqual((row.state, row.changes), ('pending', [f'Set tag netbox: {today()}']))
        self.sw.refresh_from_db()
        self.assertEqual(self.sw.custom_field_data[CF_HOSTID], 30)
        with self.assertRaises(ValidationError):
            assign(ZabbixHost.objects.get(hostid='30'), self.dev)

    def test_assign_empty_host_takes_profile(self):
        empty = zhost('31', 'DIST--Sw.01', '', groups=('5',), templates=())
        empty['interfaces'] = []
        active = zhost('32', 'active-only', '', templates=('10001',))
        active['interfaces'] = []
        client = FakeClient([empty, active])
        self.fetch(client)
        self.assertEqual(assign(ZabbixHost.objects.get(hostid='32'), self.dev).interface_type, 'agent_active')
        row = assign(ZabbixHost.objects.get(hostid='31'), self.sw)
        self.assertEqual(row.interface_type, '')
        with changelog_context(None):
            apply([row], client, LOG)
        row.refresh_from_db()
        self.assertEqual(row.state, 'ok', row.message)
        calls = dict(client.calls)
        self.assertEqual(calls['host.update']['templates'], [{'templateid': '10002'}])
        self.assertEqual((calls['hostinterface.create']['type'], calls['hostinterface.create']['ip']), (2, '10.0.0.2'))

    def set_netbox_url(self):
        settings = ZabbixSettings.load()
        settings.netbox_url = 'https://nb.example/'
        settings.save()
        return f'https://nb.example/dcim/devices/{self.dev.pk}/?zabbix='

    def test_create_sets_tag_and_link(self):
        link = self.set_netbox_url()
        client = FakeClient()
        self.fetch(client)
        with changelog_context(None):
            apply([self.row(self.dev)], client, LOG)
        params = dict(client.calls)['host.create']
        self.assertEqual(params['macros'], [{'macro': '{$NETBOX_URL}', 'value': link}])
        self.assertEqual(self.row(self.dev).state, 'ok')

    def test_takeover_adds_tag_keeps_foreign_tags_and_date(self):
        link = self.set_netbox_url()
        client = FakeClient([zhost('60', 'srv01', '10.0.0.1', tags=[{'tag': 'env', 'value': 'prod'}],
                                   macros=[{'hostmacroid': '61', 'macro': '{$NETBOX_URL}', 'value': 'old'},
                                           {'hostmacroid': '62', 'macro': '{$OTHER}', 'value': 'x'}])])
        self.fetch(client)
        row = assign(ZabbixHost.objects.get(hostid='60'), self.dev)
        self.assertEqual(row.changes, [f'Set tag netbox: {today()}', 'Set NetBox link'])
        with changelog_context(None):
            apply([row], client, LOG)
        host = client.hosts['60']
        self.assertEqual(host['tags'], [{'tag': 'env', 'value': 'prod'}, {'tag': 'netbox', 'value': today()}])
        self.assertIn(('usermacro.update', {'hostmacroid': '61', 'value': link}), client.calls)
        self.assertEqual(host['macros'][1]['value'], 'x')  # other host macros untouched
        host['tags'][1]['value'] = '2020-01-01'  # date of takeover is never changed
        self.fetch(client)
        self.assertEqual((self.row(self.dev).state, self.row(self.dev).changes), ('ok', []))

    def test_daily_disables_hosts_of_deleted_objects(self):
        client = FakeClient()
        self.fetch(client)
        with changelog_context(None):
            apply([self.row(self.dev)], client, LOG)
        hostid = self.row(self.dev).hostid
        self.dev.delete()
        self.fetch(client)
        with changelog_context(None):
            self.assertEqual(disable_orphaned(client, LOG), 1)
        self.assertEqual(client.hosts[hostid]['status'], '1')
        self.assertEqual(ZabbixHost.objects.get(hostid=hostid).state, 'disabled')
        self.assertNotIn('host.delete', client.methods())

    def test_daily_updates_only_trusted_rows(self):
        client = FakeClient([zhost('40', 'srv01', '10.0.0.1', templates=())])
        self.fetch(client)
        assign(ZabbixHost.objects.get(hostid='40'), self.dev)
        row = self.row(self.dev)
        row.templateids = None
        row.save()
        self.fetch(client)
        self.assertFalse(daily_links().exists())  # assigned manually: first write needs a manual sync
        with changelog_context(None):
            apply([row], client, LOG)
        self.dev.status = 'offline'
        self.dev.save()
        self.fetch(client)
        self.assertEqual(list(daily_links()), [self.row(self.dev)])

    def test_host_deleted_in_zabbix(self):
        client = FakeClient()
        self.fetch(client)
        with changelog_context(None):
            apply([self.row(self.dev)], client, LOG)
        client.hosts.clear()
        self.fetch(client)
        row = self.row(self.dev)
        self.assertEqual((row.hostid, row.state), (None, 'new'))
        self.dev.refresh_from_db()
        self.assertIsNone(self.dev.custom_field_data[CF_HOSTID])

    def test_apply_checks_permission_of_target(self):
        user = User.objects.create_user('limited')
        client = FakeClient()
        self.fetch(client)
        with changelog_context(user):
            counts = apply([self.row(self.dev)], client, LOG, user=user)
        self.assertEqual(counts['error'], 1)
        self.assertNotIn('host.create', client.methods())

    def test_availability(self):
        self.assertEqual(availability_of({'status': '0', 'interfaces': [{'available': '1'}]}), 'online')
        self.assertEqual(availability_of({'status': '0', 'interfaces': [{'available': '2'}]}), 'offline')
        self.assertEqual(availability_of({'status': '0', 'interfaces': [], 'active_available': '1'}), 'online')
        self.assertEqual(availability_of({'status': '1', 'interfaces': [{'available': '1'}]}), 'disabled')


class ClientTests(TestCase):
    def test_bearer_header_and_error(self):
        response = mock.Mock(is_redirect=False, status_code=200)
        response.json.return_value = {'jsonrpc': '2.0', 'error': {'message': 'Not authorized.', 'data': 'x'}, 'id': 1}
        with mock.patch('netbox_zabbix.client.requests.post', return_value=response) as post:
            with self.assertRaisesMessage(ZabbixError, 'Not authorized.'):
                ZabbixClient('https://z.example', 'tok').call('host.get')
        self.assertEqual(post.call_args.kwargs['headers']['Authorization'], 'Bearer tok')
        self.assertFalse(post.call_args.kwargs['allow_redirects'])

    def test_version_without_auth(self):
        response = mock.Mock(is_redirect=False, status_code=200)
        response.json.return_value = {'jsonrpc': '2.0', 'result': '7.0.5', 'id': 1}
        with mock.patch('netbox_zabbix.client.requests.post', return_value=response) as post:
            self.assertEqual(ZabbixClient('https://z.example', 'tok').version(), '7.0.5')
        self.assertNotIn('Authorization', post.call_args.kwargs['headers'])

    def test_settings_refuse_foreign_env_and_http(self):
        settings = ZabbixSettings.load()
        ZabbixSettings.objects.filter(pk=settings.pk).update(url='https://z.example', token_env='SECRET_KEY')
        with self.assertRaises(ZabbixError):
            ZabbixClient.from_settings()
        ZabbixSettings.objects.filter(pk=settings.pk).update(url='http://z.example', token_env='ZABBIX_API_TOKEN')
        with self.assertRaises(ZabbixError):
            ZabbixClient.from_settings()


class ViewTests(Base):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user('admin-test', is_superuser=True)
        self.client.force_login(self.user)
        self.zabbix = FakeClient([zhost('10', 'printer', '10.0.0.50')])
        catalog(self.zabbix)
        self.fetch(self.zabbix)
        with changelog_context(None):
            apply([self.row(self.dev)], self.zabbix, LOG)
        patcher = mock.patch('netbox_zabbix.sync.ZabbixClient.from_settings', return_value=self.zabbix)
        patcher.start()
        self.addCleanup(patcher.stop)

    def get(self, url):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, url)
        return response.content.decode()

    def test_goto_opens_matching_object_else_search(self):
        zbx = self.device('zabbix-server', '10.0.0.9/24', self.dev.site, self.dev.device_type, self.server_role)
        url = reverse('plugins:netbox_zabbix:goto')
        self.assertRedirects(self.client.get(url, {'q': 'Zabbix server'}), zbx.get_absolute_url(),
                             fetch_redirect_response=False)
        response = self.client.get(url, {'q': 'unknown host'})
        self.assertEqual(response.url, reverse('search') + '?q=unknown+host')

    def test_sync_overview_with_rows(self):
        html = self.get(reverse('plugins:netbox_zabbix:zabbixhost_list'))
        self.assertIn('sw01', html)
        self.assertIn('Create host sw01', html)
        self.assertIn('Sync selected', html)

    def test_orphans_with_rows(self):
        html = self.get(reverse('plugins:netbox_zabbix:orphans'))
        self.assertIn('printer', html)
        self.assertIn('10.0.0.50', html)

    def test_assign_view(self):
        orphan = ZabbixHost.objects.get(hostid='10')
        self.get(reverse('plugins:netbox_zabbix:assign', args=[orphan.pk]))
        response = self.client.post(reverse('plugins:netbox_zabbix:assign', args=[orphan.pk]), {'device': self.sw.pk})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.row(self.sw).hostid, '10')

    def test_profiles_and_catalog(self):
        self.assertIn('Linux by Zabbix agent', self.get(reverse('plugins:netbox_zabbix:monitoringprofile_list')))
        self.assertIn('Switches', self.get(self.switches.get_absolute_url()))
        self.assertIn('{$SNMP_COMMUNITY}', self.get(self.snmp.get_absolute_url()))
        self.assertIn('{$SNMP_COMMUNITY}', self.get(reverse('plugins:netbox_zabbix:snmpprofile_list')))
        self.get(reverse('plugins:netbox_zabbix:monitoringprofile_add'))
        self.assertIn('proxy-dmz', self.get(reverse('plugins:netbox_zabbix:catalog')))
        self.get(reverse('plugins:netbox_zabbix:settings'))

    def test_device_panel_tab_and_list_column(self):
        html = self.get(self.dev.get_absolute_url())
        self.assertIn('Linux servers', html)
        html = self.get(reverse('dcim:device_zabbix', args=[self.dev.pk]))
        self.assertIn('High CPU', html)
        cache.delete(AVAILABILITY_KEY)
        self.dev.refresh_from_db()
        from dcim.tables import DeviceTable
        from .tables import ZabbixStatusColumn
        self.assertIn('zabbix_status', DeviceTable(Device.objects.all()).columns.names())
        self.assertIn('Online', str(ZabbixStatusColumn().render(self.dev)))
        self.assertEqual(ZabbixStatusColumn().render(self.sw), '—')

    def test_host_config(self):
        url = reverse('plugins:netbox_zabbix:host_config', args=['device', self.sw.pk])
        self.assertIn('Linux servers', self.get(url))
        response = self.client.post(url, {'groupids': ['2'], 'interface_type': 'agent'})
        self.assertEqual(response.status_code, 302)
        row = self.row(self.sw)
        self.assertEqual((row.groupids, row.interface_type, row.state), (['2'], 'agent', 'new'))

    def test_non_superuser_cannot_change_settings(self):
        user = User.objects.create_user('plain')
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse('plugins:netbox_zabbix:settings')).status_code, 403)


class SecurityTests(Base):
    """Regression tests for SECURITY-ANALYSE-2026-11-30."""
    def setUp(self):
        super().setUp()
        self.zabbix = FakeClient()
        self.fetch(self.zabbix)
        self.user = User.objects.create_user('operator')
        grant(self.user, Device, ['view', 'change'])
        grant(self.user, ZabbixHost, ['view', 'change'])
        self.client.force_login(self.user)

    def test_goto_respects_view_constraints(self):
        other = User.objects.create_user('restricted')
        grant(other, Device, ['view'], constraints={'name': 'sw01'})
        self.client.force_login(other)
        url = reverse('plugins:netbox_zabbix:goto')
        self.assertEqual(self.client.get(url, {'q': 'SRV01'}).url, reverse('search') + '?q=SRV01')
        self.assertEqual(self.client.get(url, {'q': 'SW 01'}).url, self.sw.get_absolute_url())

    def test_medium01_group_override_needs_profile_permission(self):
        url = reverse('plugins:netbox_zabbix:host_config', args=['device', self.dev.pk])
        self.client.post(url, {'groupids': ['5'], 'templateids': ['10002'], 'interface_type': 'snmp',
                               'snmp_profile': self.snmp.pk})
        row = self.row(self.dev)
        self.assertEqual((row.groupids, row.templateids, row.interface_type), (None, None, 'snmp'))
        grant(self.user, MonitoringProfile, ['change'])
        self.client.post(url, {'groupids': ['5'], 'interface_type': 'snmp', 'snmp_profile': self.snmp.pk})
        self.assertEqual(self.row(self.dev).groupids, ['5'])

    def test_medium01_row_constraints_apply_to_config(self):
        other = User.objects.create_user('constrained')
        grant(other, Device, ['view', 'change'])
        grant(other, ZabbixHost, ['view', 'change'], constraints={'name': 'nothing-matches'})
        self.client.force_login(other)
        url = reverse('plugins:netbox_zabbix:host_config', args=['device', self.dev.pk])
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_low05_config_change_is_journaled(self):
        from extras.models import JournalEntry
        self.client.post(reverse('plugins:netbox_zabbix:host_config', args=['device', self.dev.pk]),
                         {'interface_type': 'agent_active'})
        entry = JournalEntry.objects.get(assigned_object_id=self.dev.pk)
        self.assertEqual(entry.created_by, self.user)
        self.assertIn('agent_active', entry.comments)

    def test_medium02_assigned_and_deleted_object_does_not_disable_host(self):
        self.zabbix.hosts['77'] = zhost('77', 'zabbix-server', '10.5.5.5')
        self.fetch(self.zabbix)
        assign(ZabbixHost.objects.get(hostid='77'), self.dev)
        self.dev.delete()
        self.fetch(self.zabbix)
        with changelog_context(None):
            self.assertEqual(disable_orphaned(self.zabbix, LOG), 0)
        self.assertEqual(self.zabbix.hosts['77']['status'], '0')

    def test_low01_low02_tab_uses_link_and_checks_permission(self):
        cache.delete_many([f'netbox_zabbix:status:{h}' for h in ('500', '501')])
        with changelog_context(None):
            apply([self.row(self.dev), self.row(self.sw)], self.zabbix, LOG)
        sw_hostid = self.row(self.sw).hostid
        self.dev.refresh_from_db()
        self.dev.custom_field_data[CF_HOSTID] = int(sw_hostid)  # as possible via REST API
        self.dev.save()
        with mock.patch('netbox_zabbix.sync.ZabbixClient.from_settings', return_value=self.zabbix):
            self.assertEqual(self.client.get(reverse('dcim:device_zabbix', args=[self.dev.pk])).status_code, 200)
        self.assertIsNotNone(cache.get(f'netbox_zabbix:status:{self.row(self.dev).hostid}'))
        self.assertIsNone(cache.get(f'netbox_zabbix:status:{sw_hostid}'))
        viewer = User.objects.create_user('viewer')
        grant(viewer, Device, ['view'])
        self.client.force_login(viewer)
        self.assertEqual(self.client.get(reverse('dcim:device_zabbix', args=[self.dev.pk])).status_code, 403)

    def test_low03_plaintext_snmp_secrets_are_not_stored(self):
        self.zabbix.hosts['80'] = zhost('80', 'old-switch', '10.6.6.6', itype='2', port='161',
                                        details={'version': '2', 'community': 'public'})
        self.zabbix.hosts['81'] = zhost('81', 'v3-switch', '10.6.6.7', itype='2', port='161', details={
            'version': '3', 'authpassphrase': 'secret1', 'privpassphrase': '{$PRIV}'})
        self.fetch(self.zabbix)
        self.assertEqual(ZabbixHost.objects.get(hostid='80').data['interfaces'][0]['details']['community'], '***')
        details = ZabbixHost.objects.get(hostid='81').data['interfaces'][0]['details']
        self.assertEqual((details['authpassphrase'], details['privpassphrase']), ('***', '{$PRIV}'))

    def test_low04_macro_interface_address_does_not_break_fetch(self):
        self.zabbix.hosts['90'] = zhost('90', 'macro-host', '{$HOST_IP}')
        self.fetch(self.zabbix)
        self.assertEqual(ZabbixHost.objects.get(hostid='90').state, 'orphan')


class TranslationTests(TestCase):
    def test_compiled_catalog_is_current(self):
        """django.mo is shipped (target systems usually lack gettext) - it must contain every translated msgid."""
        import gettext
        import os
        import re
        base = os.path.join(os.path.dirname(__file__), 'locale', 'de', 'LC_MESSAGES')
        po = open(os.path.join(base, 'django.po'), encoding='utf-8').read()
        with open(os.path.join(base, 'django.mo'), 'rb') as f:
            catalog = gettext.GNUTranslations(f)._catalog
        missing = [m for m in re.findall(r'^msgid "(.+)"\nmsgstr "(?!")', po, re.M)
                   if m.replace('\\"', '"') not in catalog]
        self.assertEqual(missing, [], 'django.mo is outdated - run makemessages/msgfmt (see CLAUDE.md)')
        self.assertEqual(re.findall(r'^#, .*fuzzy.*\n(?:#\|.*\n)*msgid "(.*)"', po, re.M), [], 'fuzzy (guessed) translations - fix them')
        self.assertIn('Monitoring profiles', catalog)
