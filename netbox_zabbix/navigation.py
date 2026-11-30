from django.utils.translation import gettext_lazy as _

from netbox.plugins.navigation import PluginMenuButton, PluginMenuItem


def _add(model):
    return (PluginMenuButton(f'plugins:netbox_zabbix:{model}_add', _('Add'), 'mdi mdi-plus',
                             permissions=[f'netbox_zabbix.add_{model}']),)


menu_items = (
    PluginMenuItem(link='plugins:netbox_zabbix:zabbixhost_list', link_text=_('Sync overview'),
                   permissions=['netbox_zabbix.view_zabbixhost']),
    PluginMenuItem(link='plugins:netbox_zabbix:orphans', link_text=_('Zabbix orphans'),
                   permissions=['netbox_zabbix.view_zabbixhost']),
    PluginMenuItem(link='plugins:netbox_zabbix:monitoringprofile_list', link_text=_('Monitoring profiles'),
                   permissions=['netbox_zabbix.view_monitoringprofile'], buttons=_add('monitoringprofile')),
    PluginMenuItem(link='plugins:netbox_zabbix:snmpprofile_list', link_text=_('SNMP profiles'),
                   permissions=['netbox_zabbix.view_snmpprofile'], buttons=_add('snmpprofile')),
    PluginMenuItem(link='plugins:netbox_zabbix:catalog', link_text=_('Zabbix catalog'),
                   permissions=['netbox_zabbix.view_monitoringprofile']),
    PluginMenuItem(link='plugins:netbox_zabbix:settings', link_text=_('Zabbix settings'),
                   permissions=['netbox_zabbix.change_zabbixsettings']),
)
