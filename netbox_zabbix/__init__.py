from django.db.models.signals import post_migrate
from netbox.plugins import PluginConfig


class ZabbixConfig(PluginConfig):
    name = 'netbox_zabbix'
    verbose_name = 'Zabbix'
    description = 'Provision devices and VMs as Zabbix hosts (groups, templates, agent/SNMP interfaces), live status.'
    version = '0.3.0'
    author = 'Carsten Viell'
    base_url = 'zabbix'
    min_version = '4.7.0'
    default_settings = {
        'sync_interval_min': 1440,
        'status_cache_seconds': 60,
        'catalog_cache_seconds': 300,
    }

    def ready(self):
        super().ready()
        from . import jobs  # noqa: F401  (registers the system job)
        from .custom_fields import ensure_custom_fields
        from .tables import register_status_columns
        post_migrate.connect(ensure_custom_fields, sender=self)
        register_status_columns()


config = ZabbixConfig
