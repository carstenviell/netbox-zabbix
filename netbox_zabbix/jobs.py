import uuid
from contextlib import contextmanager

from django.utils import timezone

from netbox.context_managers import event_tracking
from netbox.jobs import JobRunner, system_job
from netbox.plugins import get_plugin_config
from utilities.request import NetBoxFakeRequest

from .client import ZabbixClient
from .models import ZabbixHost, ZabbixSettings
from .sync import apply, daily_links, disable_orphaned, fetch

SERVICE_USER = 'zabbix-sync'


def service_user():
    """Changelog entries need a user; scheduled runs have none. Inactive, without usable password."""
    from users.models import User
    user, created = User.objects.get_or_create(username=SERVICE_USER, defaults={'is_active': False})
    if created:
        user.set_unusable_password()
        user.save()
    return user


@contextmanager
def changelog_context(user):
    """Like extras.jobs.ScriptJob: a fake request so changes of the host ID field appear in the changelog."""
    request = NetBoxFakeRequest({'META': {}, 'POST': {}, 'GET': {}, 'FILES': {}, 'user': user or service_user(),
                                 'path': '', 'id': uuid.uuid4()})
    with event_tracking(request):
        yield


def summary(counts):
    return ', '.join(f'{k} {v}' for k, v in sorted(counts.items())) or 'nothing to do'


@system_job(interval=get_plugin_config('netbox_zabbix', 'sync_interval_min'))
class ZabbixSyncJob(JobRunner):
    """mode='fetch': only read from Zabbix (sync overview shows new hosts and pending changes).
    mode='apply': write host_ids to Zabbix (as the requesting user, permissions checked).
    No mode (daily system job): fetch, update trusted linked hosts with pending changes, disable hosts whose
    NetBox object was deleted. New hosts are never created automatically."""
    class Meta:
        name = 'Zabbix sync'

    def run(self, *args, mode=None, host_ids=None, **kwargs):
        if mode is None and not ZabbixSettings.load().url:
            self.logger.info('Zabbix is not configured, nothing to do.')
            return
        client = ZabbixClient.from_settings()  # raises ZabbixError: job is marked as failed
        user = self.job.user if mode else None
        if mode == 'apply':
            links = ZabbixHost.objects.filter(pk__in=host_ids or []).select_related(
                'device', 'virtual_machine', 'profile', 'snmp_profile')
            with changelog_context(user):
                self.logger.info('written: ' + summary(apply(list(links), client, self.logger, user=user)))
            return
        with changelog_context(user):
            self.logger.info('fetched: ' + summary(fetch(client, self.logger)))
            if mode == 'fetch':
                return
            self.logger.info('updated: ' + summary(apply(list(daily_links()), client, self.logger)))
            self.logger.info(f'disabled: {disable_orphaned(client, self.logger)}')
        ZabbixSettings.objects.filter(pk=1).update(last_sync=timezone.now())

