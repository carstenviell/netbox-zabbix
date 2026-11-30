from django.conf import settings
from django.utils import translation
from django.utils.translation import gettext_lazy as _

CF_HOSTID = 'zabbix_hostid'


def ensure_custom_fields(sender=None, **kwargs):
    """Read-only Zabbix host ID on devices and VMs (visible in UI, API and filters). Created if missing, never
    modified. The authoritative link is ZabbixHost; this is the visible copy."""
    from core.models import ObjectType
    from dcim.models import Device
    from extras.models import CustomField
    from virtualization.models import VirtualMachine

    with translation.override(settings.LANGUAGE_CODE):
        label, description = str(_('Zabbix host ID')), str(_('Set by the Zabbix sync'))
    cf, _created = CustomField.objects.get_or_create(name=CF_HOSTID, defaults={
        'type': 'integer', 'label': label, 'description': description, 'group_name': 'Zabbix', 'weight': 200,
        'ui_editable': 'no',
    })
    cf.object_types.add(ObjectType.objects.get_for_model(Device), ObjectType.objects.get_for_model(VirtualMachine))


def hostid_of(obj):
    value = (getattr(obj, 'custom_field_data', None) or {}).get(CF_HOSTID)
    return str(value) if value else None
