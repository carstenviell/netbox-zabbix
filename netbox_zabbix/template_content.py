from netbox.plugins import PluginTemplateExtension


class ZabbixPanel(PluginTemplateExtension):
    """Link, effective profile and sync state. DB and cached catalog only, no live API call."""
    models = ['dcim.device', 'virtualization.virtualmachine']

    def right_page(self):
        user = self.context['request'].user
        if not user.has_perm('netbox_zabbix.view_zabbixhost'):
            return ''
        from .views import panel_context
        return self.render('netbox_zabbix/panel.html', extra_context=panel_context(self.context['object']))


template_extensions = [ZabbixPanel]
