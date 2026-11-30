import django_tables2 as tables
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy as _

from netbox.tables import NetBoxTable, columns

from .custom_fields import hostid_of
from .models import MonitoringProfile, SNMPProfile, ZabbixHost
from .sync import availability, names, safe_catalog

STATE_COLORS = {'new': 'info', 'pending': 'warning', 'ok': 'success', 'error': 'danger', 'orphan': 'warning',
                'suggested': 'info', 'disabled': 'secondary'}
AVAILABILITY = {'online': ('success', _('Online')), 'offline': ('danger', _('Offline')),
                'unknown': ('secondary', _('Unknown')), 'disabled': ('dark', _('Disabled'))}
SHOWN_CHANGES = 3


def availability_badge(hostid):
    if not hostid:
        return '—'
    color, label = AVAILABILITY.get(availability().get(str(hostid)), ('light', '?'))
    return format_html('<span class="badge text-bg-{}">{}</span>', color, label)


class ZabbixStatusColumn(tables.Column):
    """Online state from Zabbix in the core device/VM lists (one cached API call per page)."""
    def __init__(self):
        super().__init__(empty_values=(), orderable=False, verbose_name=_('Zabbix status'))

    def render(self, record):
        return availability_badge(hostid_of(record))


def register_status_columns():
    from dcim.tables import DeviceTable
    from utilities.tables import register_table_column
    from virtualization.tables import VirtualMachineTable
    register_table_column(ZabbixStatusColumn(), 'zabbix_status', DeviceTable, VirtualMachineTable)


class SNMPProfileTable(NetBoxTable):
    name = tables.Column(linkify=True)
    tags = columns.TagColumn(url_name='plugins:netbox_zabbix:snmpprofile_list')

    class Meta(NetBoxTable.Meta):
        model = SNMPProfile
        fields = ('pk', 'id', 'name', 'version', 'port', 'community', 'security_name', 'security_level',
                  'description', 'tags', 'created', 'last_updated')
        default_columns = ('name', 'version', 'port', 'community', 'security_name', 'description')


class MonitoringProfileTable(NetBoxTable):
    name = tables.Column(linkify=True)
    roles = columns.ManyToManyColumn(linkify_item=True)
    platforms = columns.ManyToManyColumn(linkify_item=True)
    snmp_profile = tables.Column(linkify=True)
    groupids = tables.Column(orderable=False, verbose_name=_('Host groups'))
    templateids = tables.Column(orderable=False, verbose_name=_('Templates'))
    tags = columns.TagColumn(url_name='plugins:netbox_zabbix:monitoringprofile_list')

    class Meta(NetBoxTable.Meta):
        model = MonitoringProfile
        fields = ('pk', 'id', 'name', 'weight', 'roles', 'platforms', 'groupids', 'templateids', 'interface_type',
                  'port', 'snmp_profile', 'description', 'tags', 'created', 'last_updated')
        default_columns = ('name', 'weight', 'roles', 'platforms', 'groupids', 'templateids', 'interface_type')

    def render_groupids(self, value):
        return names(value, safe_catalog()['groups']) or '—'

    def render_templateids(self, value):
        return names(value, safe_catalog()['templates']) or '—'


class _HostTable(NetBoxTable):
    actions = columns.ActionsColumn(actions=())  # no generic edit/delete views
    hostid = tables.Column(verbose_name=_('Host ID'))
    state = tables.Column()
    ignored = columns.BooleanColumn(verbose_name=_('Ignored'))
    availability = tables.Column(empty_values=(), orderable=False, verbose_name=_('Zabbix status'))

    user = None

    def configure(self, request):
        self.user = request.user  # needed to hide objects/changes the user may not see
        super().configure(request)

    def linked(self, obj):
        if obj is None:
            return '—'
        if self.user is None or not type(obj).objects.restrict(self.user, 'view').filter(pk=obj.pk).exists():
            return format_html('<span class="text-muted">{}</span>', _('(no access)'))
        return format_html('<a href="{}">{}</a>', obj.get_absolute_url(), obj)

    def render_state(self, record):
        return format_html('<span class="badge text-bg-{}" title="{}">{}</span>',
                           STATE_COLORS.get(record.state, 'secondary'), record.message, record.get_state_display())

    def render_availability(self, record):
        return availability_badge(record.hostid)


class ZabbixHostTable(_HostTable):
    """Sync overview: rows with a NetBox object."""
    target = tables.Column(empty_values=(), orderable=False, verbose_name=_('NetBox object'))
    profile = tables.Column(empty_values=(), verbose_name=_('Profile'))
    changes = tables.Column(empty_values=(), orderable=False, verbose_name=_('Pending changes'))
    row_actions = tables.TemplateColumn(template_name='netbox_zabbix/inc/row_actions.html', orderable=False,
                                        verbose_name='')

    class Meta(NetBoxTable.Meta):
        model = ZabbixHost
        fields = ('pk', 'target', 'hostid', 'name', 'profile', 'state', 'changes', 'message', 'availability',
                  'ignored', 'last_seen', 'row_actions')
        default_columns = ('target', 'hostid', 'profile', 'state', 'changes', 'availability', 'row_actions')

    def render_target(self, record):
        return self.linked(record.target)

    def render_profile(self, record):
        if record.profile:
            return format_html('<a href="{}">{}</a>', record.profile.get_absolute_url(), record.profile)
        return format_html('<span class="text-muted">{}</span>', _('automatic'))

    def render_changes(self, record):
        changes = record.changes or []
        if not changes:
            return '—'
        # constant separator: format_html() without arguments raises TypeError since Django 6 (NetBox 4.7)
        shown = format_html_join(mark_safe('<br>'), '{}', ((c,) for c in changes[:SHOWN_CHANGES]))
        more = len(changes) - SHOWN_CHANGES
        if more <= 0:
            return format_html('<span class="small">{}</span>', shown)
        return format_html('<span class="small">{}<br><span class="text-muted" title="{}">{}</span></span>', shown,
                           '\n'.join(changes), _('+ %(n)d more') % {'n': more})


class OrphanTable(_HostTable):
    """Zabbix hosts without NetBox object."""
    visible_name = tables.Column(accessor='data__name', orderable=False, verbose_name=_('Visible name'))
    addresses = tables.Column(empty_values=(), orderable=False, verbose_name=_('Interfaces'))
    suggestion = tables.Column(empty_values=(), orderable=False, verbose_name=_('Suggestion'))
    row_actions = tables.TemplateColumn(template_name='netbox_zabbix/inc/orphan_row_actions.html', orderable=False,
                                        verbose_name='')

    class Meta(NetBoxTable.Meta):
        model = ZabbixHost
        fields = ('pk', 'hostid', 'name', 'visible_name', 'addresses', 'state', 'suggestion', 'availability',
                  'ignored', 'last_seen', 'row_actions')
        default_columns = ('hostid', 'name', 'visible_name', 'addresses', 'state', 'suggestion', 'availability',
                           'row_actions')

    def render_addresses(self, record):
        ifaces = record.data.get('interfaces') or []
        return ', '.join(i.get('ip') or i.get('dns') or '' for i in ifaces) or '—'

    def render_suggestion(self, record):
        return self.linked(record.suggestion)
