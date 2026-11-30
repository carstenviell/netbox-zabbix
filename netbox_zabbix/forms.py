from django import forms
from django.utils.translation import gettext_lazy as _

from dcim.models import Device, DeviceRole, Platform
from netbox.forms import NetBoxModelFilterSetForm, NetBoxModelForm
from utilities.forms.fields import CommentField, DynamicModelChoiceField, DynamicModelMultipleChoiceField
from utilities.forms.rendering import FieldSet
from virtualization.models import VirtualMachine

from .models import INTERFACE_CHOICES, MonitoringProfile, SNMPProfile, ZabbixHost, ZabbixSettings
from .sync import safe_catalog

CATALOG_FIELDS = (('groupids', 'groups'), ('templateids', 'templates'), ('proxyid', 'proxies'))


class CatalogMixin:
    """Choices for host groups, templates and proxies come live from Zabbix (cached). Current values stay
    selectable when Zabbix is unreachable or an object was deleted there."""
    def init_catalog(self):
        cat = safe_catalog()
        self.catalog_error = cat.get('error')
        for field, key in CATALOG_FIELDS:
            if field not in self.fields:
                continue
            options = dict(cat[key])
            current = self.initial.get(field) or []
            for value in [current] if isinstance(current, str) else current:
                options.setdefault(str(value), f'#{value}')
            choices = sorted(options.items(), key=lambda kv: kv[1].lower())
            self.fields[field].choices = [('', '---------')] + choices if field == 'proxyid' else choices


class ZabbixSettingsForm(forms.ModelForm):
    class Meta:
        model = ZabbixSettings
        fields = ('url', 'token_env', 'verify_tls', 'ca_bundle', 'timeout', 'netbox_url')


class SNMPProfileForm(NetBoxModelForm):
    comments = CommentField()

    fieldsets = (
        FieldSet('name', 'version', 'port', 'bulk', 'description', name=_('SNMP profile')),
        FieldSet('community', name='SNMPv1/v2c'),
        FieldSet('security_name', 'security_level', 'auth_protocol', 'auth_passphrase', 'priv_protocol',
                 'priv_passphrase', 'context_name', name='SNMPv3'),
        FieldSet('tags', name=_('Other')),
    )

    class Meta:
        model = SNMPProfile
        fields = ('name', 'version', 'port', 'bulk', 'community', 'security_name', 'security_level', 'auth_protocol',
                  'auth_passphrase', 'priv_protocol', 'priv_passphrase', 'context_name', 'description', 'comments',
                  'tags')


class MonitoringProfileForm(CatalogMixin, NetBoxModelForm):
    roles = DynamicModelMultipleChoiceField(label=_('Roles'), queryset=DeviceRole.objects.all(), required=False)
    platforms = DynamicModelMultipleChoiceField(label=_('Platforms'), queryset=Platform.objects.all(),
                                                required=False)
    groupids = forms.MultipleChoiceField(label=_('Host groups'), required=False)
    templateids = forms.MultipleChoiceField(label=_('Templates'), required=False)
    proxyid = forms.ChoiceField(label=_('Proxy'), required=False,
                                help_text=_('Empty: proxy setting in Zabbix is left unchanged'))
    # plain field: the plugin has no REST API for the dynamic (API-backed) selector
    snmp_profile = forms.ModelChoiceField(label=_('SNMP profile'), queryset=SNMPProfile.objects.all(), required=False)
    comments = CommentField()

    fieldsets = (
        FieldSet('name', 'weight', 'description', name=_('Profile')),
        FieldSet('roles', 'platforms', name=_('Applies to (empty = all)')),
        FieldSet('groupids', 'templateids', 'interface_type', 'port', 'snmp_profile', 'proxyid', name='Zabbix'),
        FieldSet('tags', name=_('Other')),
    )

    class Meta:
        model = MonitoringProfile
        fields = ('name', 'weight', 'roles', 'platforms', 'groupids', 'templateids', 'interface_type', 'port',
                  'snmp_profile', 'proxyid', 'description', 'comments', 'tags')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.init_catalog()


class HostConfigForm(CatalogMixin, forms.ModelForm):
    """Overrides of one device/VM. Empty fields: value of the monitoring profile."""
    profile = forms.ModelChoiceField(label=_('Monitoring profile'), queryset=MonitoringProfile.objects.all(),
                                     required=False, empty_label=_('Automatic (by role and platform)'))
    groupids = forms.MultipleChoiceField(label=_('Host groups'), required=False,
                                         help_text=_('Empty: host groups of the profile'))
    templateids = forms.MultipleChoiceField(label=_('Templates'), required=False,
                                            help_text=_('Empty: templates of the profile'))
    interface_type = forms.ChoiceField(label=_('Connection type'), required=False,
                                       choices=[('', _('From profile'))] + INTERFACE_CHOICES)
    port = forms.IntegerField(label=_('Port'), required=False, min_value=1, max_value=65535,
                              help_text=_('Empty: port of the profile or default port'))
    snmp_profile = forms.ModelChoiceField(label=_('SNMP profile'), queryset=SNMPProfile.objects.all(),
                                          required=False, empty_label=_('From profile'))

    class Meta:
        model = ZabbixHost
        fields = ('profile', 'groupids', 'templateids', 'interface_type', 'port', 'snmp_profile')

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.init_catalog()
        # own host groups/templates decide Zabbix permissions and what runs on the host: same power as editing a
        # monitoring profile (SEC MEDIUM-01). Disabled fields keep their current value.
        if user is None or not user.has_perm('netbox_zabbix.change_monitoringprofile'):
            for field in ('groupids', 'templateids'):
                self.fields[field].disabled = True
                self.fields[field].help_text = _('Requires the permission to change monitoring profiles.')

    def clean_groupids(self):
        return self.cleaned_data['groupids'] or None

    def clean_templateids(self):
        return self.cleaned_data['templateids'] or None


class ZabbixHostFilterForm(forms.Form):
    q = forms.CharField(required=False, label=_('Search'))
    state = forms.MultipleChoiceField(choices=ZabbixHost.STATE_CHOICES, required=False, label=_('State'))
    ignored = forms.NullBooleanField(required=False, label=_('Ignored'), widget=forms.Select(choices=(
        ('', '---------'), ('true', _('Yes')), ('false', _('No')))))
    fieldsets = (FieldSet('q', 'state', 'ignored'),)


class SNMPProfileFilterForm(NetBoxModelFilterSetForm):
    model = SNMPProfile


class MonitoringProfileFilterForm(NetBoxModelFilterSetForm):
    model = MonitoringProfile


class AssignForm(forms.Form):
    """Orphans: link a Zabbix host to a device or VM the user may change and that has no Zabbix host yet."""
    device = DynamicModelChoiceField(label=_('Device'), queryset=Device.objects.none(), required=False)
    virtual_machine = DynamicModelChoiceField(label=_('Virtual machine'), queryset=VirtualMachine.objects.none(),
                                              required=False)

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        for field, model in (('device', Device), ('virtual_machine', VirtualMachine)):
            self.fields[field].queryset = model.objects.restrict(user, 'change').exclude(
                zabbix_host__hostid__isnull=False)

    def clean(self):
        data = super().clean()
        if bool(data.get('device')) == bool(data.get('virtual_machine')):
            raise forms.ValidationError(_('Select either a device or a virtual machine.'))
        return data

    @property
    def target(self):
        return self.cleaned_data.get('device') or self.cleaned_data.get('virtual_machine')
