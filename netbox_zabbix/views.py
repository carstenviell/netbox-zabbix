import logging

from django.contrib import messages
from django.contrib.auth.mixins import PermissionRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import urlencode
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views import View

from dcim.models import Device
from extras.models import JournalEntry
from extras.ui.panels import CustomFieldsPanel, TagsPanel
from netbox.object_actions import AddObject, BulkDelete
from netbox.ui import attrs, layout
from netbox.ui.panels import CommentsPanel, ObjectAttributesPanel, ObjectsTablePanel
from netbox.views import generic
from utilities.request import safe_for_redirect
from utilities.views import ConditionalLoginRequiredMixin, ViewTab, register_model_view
from virtualization.models import VirtualMachine

from . import filtersets, forms, tables
from .client import ZabbixClient, ZabbixError
from .jobs import ZabbixSyncJob
from .models import MonitoringProfile, SNMPProfile, ZabbixHost, ZabbixSettings
from .object_actions import BulkIgnoreSelected, BulkSyncSelected, BulkUnignoreSelected
from .sync import (assign, catalog, config_row, effective, evaluate, field_of, live_status, name_matches, names,
                   reject_suggestion, safe_catalog)

CHANGE = 'netbox_zabbix.change_zabbixhost'
LOG = logging.getLogger('netbox_zabbix')
TARGET_MODELS = {'device': Device, 'virtualmachine': VirtualMachine}


class SuperuserMixin:
    """The settings decide where the API token is sent - changes are for superusers only."""
    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_superuser:
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)


def _return_url(request, default):
    url = request.POST.get('return_url') or request.GET.get('return_url')
    return url if url and safe_for_redirect(url) else reverse(default)


def journal(target, user, text):
    """Overrides and assignments live in ZabbixHost (no changelog): leave a trace on the object (SEC LOW-05)."""
    JournalEntry.objects.create(assigned_object=target, created_by=user, kind='info', comments=text)


def _selected(request, queryset, filterset):
    """pks of the ticked rows, or all filtered rows ("select all")."""
    if request.POST.get('_all'):
        return list(filterset(request.GET, queryset=queryset).qs.values_list('pk', flat=True))
    pks = [pk for pk in request.POST.getlist('pk') if pk.isdigit()]  # malformed values: ignore, no HTTP 500
    return list(queryset.filter(pk__in=pks).values_list('pk', flat=True))


# -- settings ----------------------------------------------------------------------------------
class SettingsView(SuperuserMixin, View):
    template_name = 'netbox_zabbix/settings.html'

    def get(self, request):
        return render(request, self.template_name, {
            'form': forms.ZabbixSettingsForm(instance=ZabbixSettings.load()), 'settings': ZabbixSettings.load()})

    def post(self, request):
        settings = ZabbixSettings.load()
        settings.snapshot()
        form = forms.ZabbixSettingsForm(request.POST, instance=settings)
        if form.is_valid():
            form.save()
            messages.success(request, _('Settings saved.'))
            return redirect('plugins:netbox_zabbix:settings')
        return render(request, self.template_name, {'form': form, 'settings': settings})


class TestConnectionView(SuperuserMixin, View):
    def post(self, request):
        try:
            client = ZabbixClient.from_settings()
            version = client.version()
            count = client.call('host.get', {'countOutput': True})  # checks the token
        except ZabbixError as exc:
            messages.error(request, _('Connection failed: %(err)s') % {'err': exc})
        else:
            messages.success(request, _('Connected to Zabbix %(version)s, %(count)s hosts visible.') % {
                'version': version, 'count': count})
        return redirect('plugins:netbox_zabbix:settings')


class CatalogView(PermissionRequiredMixin, View):
    permission_required = 'netbox_zabbix.view_monitoringprofile'

    def get(self, request):
        try:
            cat, error = catalog(refresh=request.GET.get('refresh') == '1'), None
        except ZabbixError as exc:
            cat, error = {'groups': {}, 'templates': {}, 'proxies': {}}, str(exc)
        def rows(key):
            return sorted(cat[key].items(), key=lambda kv: kv[1].lower())
        return render(request, 'netbox_zabbix/catalog.html', {
            'error': error, 'groups': rows('groups'), 'templates': rows('templates'), 'proxies': rows('proxies')})


# -- SNMP and monitoring profiles ------------------------------------------------------------------
class SNMPProfilePanel(ObjectAttributesPanel):
    name = attrs.TextAttr('name')
    version = attrs.ChoiceAttr('version', label=gettext_lazy('SNMP version'))
    port = attrs.NumericAttr('port', label=gettext_lazy('Port'))
    bulk = attrs.BooleanAttr('bulk', label=gettext_lazy('Bulk requests'))
    community = attrs.TextAttr('community', label=gettext_lazy('Community'), style='font-monospace')
    security_name = attrs.TextAttr('security_name', label=gettext_lazy('Security name'))
    security_level = attrs.ChoiceAttr('security_level', label=gettext_lazy('Security level'))
    auth_protocol = attrs.ChoiceAttr('auth_protocol', label=gettext_lazy('Authentication protocol'))
    auth_passphrase = attrs.TextAttr('auth_passphrase', label=gettext_lazy('Authentication passphrase'),
                                     style='font-monospace')
    priv_protocol = attrs.ChoiceAttr('priv_protocol', label=gettext_lazy('Privacy protocol'))
    priv_passphrase = attrs.TextAttr('priv_passphrase', label=gettext_lazy('Privacy passphrase'),
                                     style='font-monospace')
    context_name = attrs.TextAttr('context_name', label=gettext_lazy('Context name'))
    description = attrs.TextAttr('description')


class MonitoringProfilePanel(ObjectAttributesPanel):
    name = attrs.TextAttr('name')
    weight = attrs.NumericAttr('weight', label=gettext_lazy('Weight'))
    interface_type = attrs.ChoiceAttr('interface_type', label=gettext_lazy('Connection type'))
    port = attrs.NumericAttr('port', label=gettext_lazy('Port'))
    snmp_profile = attrs.RelatedObjectAttr('snmp_profile', linkify=True, label=gettext_lazy('SNMP profile'))
    description = attrs.TextAttr('description')


class ZabbixAssignmentPanel(ObjectAttributesPanel):
    """Names of groups/templates/proxy from the (cached) Zabbix catalog."""
    roles = attrs.TemplatedAttr('roles', label=gettext_lazy('Roles'),
                                template_name='netbox_zabbix/inc/attr_objects.html')
    platforms = attrs.TemplatedAttr('platforms', label=gettext_lazy('Platforms'),
                                    template_name='netbox_zabbix/inc/attr_objects.html')
    groups = attrs.TextAttr('group_names', label=gettext_lazy('Host groups'))
    templates = attrs.TextAttr('template_names', label=gettext_lazy('Templates'))
    proxy = attrs.TextAttr('proxy_name', label=gettext_lazy('Proxy'))


@register_model_view(SNMPProfile, 'list', path='', detail=False)
class SNMPProfileListView(generic.ObjectListView):
    queryset = SNMPProfile.objects.all()
    filterset = filtersets.SNMPProfileFilterSet
    filterset_form = forms.SNMPProfileFilterForm
    table = tables.SNMPProfileTable
    actions = (AddObject, BulkDelete)


@register_model_view(SNMPProfile)
class SNMPProfileView(generic.ObjectView):
    queryset = SNMPProfile.objects.all()
    template_name = 'generic/object.html'
    layout = layout.SimpleLayout(
        left_panels=[SNMPProfilePanel(), TagsPanel()],
        right_panels=[CommentsPanel(), CustomFieldsPanel()],
        bottom_panels=[ObjectsTablePanel('netbox_zabbix.monitoringprofile',
                                         filters={'snmp_profile_id': lambda ctx: ctx['object'].pk},
                                         title=gettext_lazy('Monitoring profiles'))],
    )


@register_model_view(SNMPProfile, 'add', detail=False)
@register_model_view(SNMPProfile, 'edit')
class SNMPProfileEditView(generic.ObjectEditView):
    queryset = SNMPProfile.objects.all()
    form = forms.SNMPProfileForm


@register_model_view(SNMPProfile, 'delete')
class SNMPProfileDeleteView(generic.ObjectDeleteView):
    queryset = SNMPProfile.objects.all()


@register_model_view(SNMPProfile, 'bulk_delete', path='delete', detail=False)
class SNMPProfileBulkDeleteView(generic.BulkDeleteView):
    queryset = SNMPProfile.objects.all()
    filterset = filtersets.SNMPProfileFilterSet
    table = tables.SNMPProfileTable


@register_model_view(MonitoringProfile, 'list', path='', detail=False)
class MonitoringProfileListView(generic.ObjectListView):
    queryset = MonitoringProfile.objects.prefetch_related('roles', 'platforms').select_related('snmp_profile')
    filterset = filtersets.MonitoringProfileFilterSet
    filterset_form = forms.MonitoringProfileFilterForm
    table = tables.MonitoringProfileTable
    actions = (AddObject, BulkDelete)


@register_model_view(MonitoringProfile)
class MonitoringProfileView(generic.ObjectView):
    queryset = MonitoringProfile.objects.all()
    template_name = 'generic/object.html'
    layout = layout.SimpleLayout(
        left_panels=[MonitoringProfilePanel(), TagsPanel()],
        right_panels=[ZabbixAssignmentPanel(title='Zabbix'), CommentsPanel(), CustomFieldsPanel()],
    )

    def get_object(self, **kwargs):
        obj = super().get_object(**kwargs)
        cat = safe_catalog()
        obj.group_names = names(obj.groupids, cat['groups'])
        obj.template_names = names(obj.templateids, cat['templates'])
        obj.proxy_name = cat['proxies'].get(obj.proxyid, obj.proxyid) if obj.proxyid else ''
        return obj


@register_model_view(MonitoringProfile, 'add', detail=False)
@register_model_view(MonitoringProfile, 'edit')
class MonitoringProfileEditView(generic.ObjectEditView):
    queryset = MonitoringProfile.objects.all()
    form = forms.MonitoringProfileForm


@register_model_view(MonitoringProfile, 'delete')
class MonitoringProfileDeleteView(generic.ObjectDeleteView):
    queryset = MonitoringProfile.objects.all()


@register_model_view(MonitoringProfile, 'bulk_delete', path='delete', detail=False)
class MonitoringProfileBulkDeleteView(generic.BulkDeleteView):
    queryset = MonitoringProfile.objects.all()
    filterset = filtersets.MonitoringProfileFilterSet
    table = tables.MonitoringProfileTable


# -- sync overview (rows with a NetBox object) -----------------------------------------------------
LINKED = Q(device__isnull=False) | Q(virtual_machine__isnull=False)


class SyncOverviewView(generic.ObjectListView):
    queryset = ZabbixHost.objects.filter(LINKED).select_related('device', 'virtual_machine', 'profile')
    filterset = filtersets.ZabbixHostFilterSet
    filterset_form = forms.ZabbixHostFilterForm
    table = tables.ZabbixHostTable
    template_name = 'netbox_zabbix/sync_list.html'
    actions = (BulkSyncSelected, BulkIgnoreSelected, BulkUnignoreSelected)

    def get(self, request, *args, **kwargs):
        if 'ignored' not in request.GET:  # default view: hide ignored rows
            request.GET = request.GET.copy()
            request.GET['ignored'] = 'false'
        return super().get(request, *args, **kwargs)


class FetchView(PermissionRequiredMixin, View):
    """Read from Zabbix only: nothing is written to Zabbix."""
    permission_required = CHANGE

    def post(self, request):
        job = ZabbixSyncJob.enqueue(user=request.user, mode='fetch')
        messages.success(request, _('Fetching from Zabbix enqueued. Nothing is changed in Zabbix yet.'))
        return redirect(job.get_absolute_url())


class BulkSyncView(PermissionRequiredMixin, View):
    """Write the selected rows to Zabbix (create or update) as the requesting user."""
    permission_required = CHANGE

    def post(self, request):
        ids = _selected(request, ZabbixHost.objects.restrict(request.user, 'change').filter(LINKED),
                        filtersets.ZabbixHostFilterSet)
        if not ids:
            messages.warning(request, _('No objects selected.'))
            return redirect(_return_url(request, 'plugins:netbox_zabbix:zabbixhost_list'))
        job = ZabbixSyncJob.enqueue(user=request.user, mode='apply', host_ids=ids)
        messages.success(request, _('Sync of %(count)d object(s) enqueued.') % {'count': len(ids)})
        return redirect(job.get_absolute_url())


class BulkIgnoreView(PermissionRequiredMixin, View):
    """Used by the sync overview and the orphans page."""
    permission_required = CHANGE
    ignore = True

    def post(self, request):
        qs = ZabbixHost.objects.restrict(request.user, 'change')
        ids = _selected(request, qs, filtersets.ZabbixHostFilterSet)
        count = qs.filter(pk__in=ids).update(ignored=self.ignore)
        msg = _('%(count)d object(s) ignored.') if self.ignore else _('%(count)d object(s) no longer ignored.')
        messages.success(request, msg % {'count': count})
        return redirect(_return_url(request, 'plugins:netbox_zabbix:zabbixhost_list'))


class RowMixin(PermissionRequiredMixin):
    permission_required = CHANGE

    def row(self, request, pk):
        return get_object_or_404(ZabbixHost.objects.restrict(request.user, 'change'), pk=pk)


class ToggleIgnoreView(RowMixin, View):
    template_name = 'netbox_zabbix/confirm.html'

    def get(self, request, pk):
        row = self.row(request, pk)
        question = _('Stop ignoring %(name)s?') if row.ignored else \
            _('Ignore %(name)s? It is not written to Zabbix and not suggested, also not by the daily sync.')
        return render(request, self.template_name, {
            'question': question % {'name': row}, 'return_url': _return_url(request, 'plugins:netbox_zabbix:orphans')})

    def post(self, request, pk):
        row = self.row(request, pk)
        ZabbixHost.objects.filter(pk=row.pk).update(ignored=not row.ignored)
        return redirect(_return_url(request, 'plugins:netbox_zabbix:orphans'))


# -- orphans (Zabbix hosts without NetBox object) --------------------------------------------------
class OrphanListView(generic.ObjectListView):
    queryset = ZabbixHost.objects.filter(device__isnull=True, virtual_machine__isnull=True, hostid__isnull=False) \
        .select_related('suggested_device', 'suggested_vm')
    filterset = filtersets.ZabbixHostFilterSet
    filterset_form = forms.ZabbixHostFilterForm
    table = tables.OrphanTable
    template_name = 'netbox_zabbix/orphan_list.html'
    actions = (BulkIgnoreSelected, BulkUnignoreSelected)

    def get(self, request, *args, **kwargs):
        if 'ignored' not in request.GET:
            request.GET = request.GET.copy()
            request.GET['ignored'] = 'false'
        return super().get(request, *args, **kwargs)


class OrphanRowMixin(RowMixin):
    def row(self, request, pk):
        row = super().row(request, pk)
        if row.target is not None or not row.hostid:
            raise Http404
        return row


class AssignView(OrphanRowMixin, View):
    """Link a Zabbix host to an existing device/VM; its current configuration becomes the object's overrides."""
    template_name = 'netbox_zabbix/assign.html'

    def get(self, request, pk):
        row = self.row(request, pk)
        initial = {}
        if row.suggestion is not None:
            initial['device' if row.suggested_device else 'virtual_machine'] = row.suggestion.pk
        return render(request, self.template_name, {
            'row': row, 'form': forms.AssignForm(user=request.user, initial=initial)})

    def post(self, request, pk):
        row = self.row(request, pk)
        form = forms.AssignForm(request.POST, user=request.user)
        if form.is_valid():
            target = form.target
            try:
                assign(row, target)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                journal(target, request.user, _('Linked to Zabbix host %(name)s (ID %(id)s).') % {
                    'name': row.name, 'id': row.hostid})
                messages.success(request, _('%(name)s linked to %(obj)s. Review the pending changes and sync.') % {
                    'name': row.name, 'obj': target})
                return redirect(reverse('plugins:netbox_zabbix:zabbixhost_list') + '?' + urlencode({'q': row.hostid}))
        return render(request, self.template_name, {'row': row, 'form': form})


class RejectSuggestionView(OrphanRowMixin, View):
    template_name = 'netbox_zabbix/confirm.html'

    def get(self, request, pk):
        row = self.row(request, pk)
        if row.suggestion is None:
            raise Http404
        return render(request, self.template_name, {
            'question': _('Reject %(obj)s as suggestion for %(name)s? It will not be suggested again.') % {
                'obj': row.suggestion, 'name': row.name},
            'return_url': _return_url(request, 'plugins:netbox_zabbix:orphans')})

    def post(self, request, pk):
        reject_suggestion(self.row(request, pk))
        return redirect(_return_url(request, 'plugins:netbox_zabbix:orphans'))


# -- device / VM pages ---------------------------------------------------------------------------
class GotoView(ConditionalLoginRequiredMixin, View):
    """Target of the Zabbix URL script for hosts without own link: opens the one Device/VM whose name matches
    (see sync.name_keys), otherwise the NetBox search."""
    def get(self, request):
        q = request.GET.get('q', '').strip()
        found = []
        for model in TARGET_MODELS.values():
            qs = model.objects.restrict(request.user, 'view')
            found += list(qs.filter(pk__in=name_matches(qs, [q]))[:2]) if q else []
        if len(found) == 1:
            return redirect(found[0].get_absolute_url())
        return redirect(reverse('search') + '?' + urlencode({'q': q}))


class HostConfigView(PermissionRequiredMixin, View):
    """Overrides of one device/VM (profile, groups, templates, connection type, SNMP profile)."""
    permission_required = CHANGE
    template_name = 'netbox_zabbix/host_config.html'

    def target(self, request, kind, pk):
        if kind not in TARGET_MODELS:
            raise Http404
        return get_object_or_404(TARGET_MODELS[kind].objects.restrict(request.user, 'change'), pk=pk)

    def row(self, request, target):
        row = config_row(target)
        # object permission constraints on the Zabbix host row apply too, not only the model permission
        if row.pk and not ZabbixHost.objects.restrict(request.user, 'change').filter(pk=row.pk).exists():
            raise PermissionDenied
        return row

    def get(self, request, kind, pk):
        target = self.target(request, kind, pk)
        form = forms.HostConfigForm(instance=self.row(request, target), user=request.user)
        return render(request, self.template_name, {'object': target, 'form': form})

    def post(self, request, kind, pk):
        target = self.target(request, kind, pk)
        form = forms.HostConfigForm(request.POST, instance=self.row(request, target), user=request.user)
        if form.is_valid():
            row = form.save()
            if form.changed_data:
                journal(target, request.user, _('Zabbix settings changed: %(fields)s') % {'fields': ', '.join(
                    f'{form.fields[f].label}: {form.cleaned_data[f] or "—"}' for f in form.changed_data)})
            if evaluate(row, safe_catalog()) is None:
                messages.warning(request, _('%(obj)s is not monitored: it is not active or has no primary IP.') % {
                    'obj': target})
            else:
                messages.success(request, _('Zabbix settings of %(obj)s saved. Sync to apply them.') % {'obj': target})
            return redirect(target.get_absolute_url())
        return render(request, self.template_name, {'object': target, 'form': form})


def linked_hostid(obj):
    """Host ID from the plugin's own link, not from the custom field: that one can be written via the REST API
    and would show the live data of any Zabbix host (SEC LOW-01)."""
    row = ZabbixHost.objects.filter(**{field_of(obj): obj}).only('hostid').first()
    return row.hostid if row else None


def _register_tab(model):
    """"Zabbix" tab on device/VM pages; Zabbix is only queried when the tab is opened."""
    @register_model_view(model, 'zabbix', path='zabbix')
    class ZabbixTabView(generic.ObjectView):
        queryset = model.objects.all()
        template_name = 'netbox_zabbix/status_tab.html'
        tab = ViewTab(label='Zabbix', visible=lambda obj: bool(linked_hostid(obj)), weight=2700,
                      permission='netbox_zabbix.view_zabbixhost')

        def get_extra_context(self, request, instance):
            # ViewTab.permission only hides the tab; the URL itself must be checked (SEC LOW-02)
            if not ZabbixHost.objects.restrict(request.user, 'view').filter(**{field_of(instance): instance}).exists():
                raise PermissionDenied
            hostid = linked_hostid(instance)
            return {'hostid': hostid, **(live_status(hostid) if hostid else {})}
    ZabbixTabView.__name__ = ZabbixTabView.__qualname__ = f'{model.__name__}ZabbixView'


for _model in (Device, VirtualMachine):
    _register_tab(_model)


def panel_context(obj):
    """Template content for the device/VM panel (DB and cached catalog only, no live call)."""
    row = ZabbixHost.objects.filter(**{'device' if isinstance(obj, Device) else 'virtual_machine': obj}) \
        .select_related('profile', 'snmp_profile').first()
    context = {'row': row, 'kind': obj._meta.model_name}
    if row is not None:
        try:
            cfg = effective(row)
        except ValidationError as exc:
            context['config_error'] = '; '.join(exc.messages)
        else:
            cat = safe_catalog()
            context['cfg'] = cfg
            context['group_names'] = names(cfg['groupids'], cat['groups'])
            context['template_names'] = names(cfg['templateids'], cat['templates'])
        settings = ZabbixSettings.load()
        if row.hostid and settings.url:
            context['zabbix_url'] = f"{settings.url.rstrip('/')}/zabbix.php?action=popup&popup=host.edit" \
                                    f"&hostid={row.hostid}"
    return context
