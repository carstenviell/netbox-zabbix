import re
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.db import models
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from netbox.models import NetBoxModel
from utilities.querysets import RestrictedQuerySet

ENV_PREFIX = 'ZABBIX_'
MACRO_RE = r'\{\$[A-Z0-9_.]+(?::[^}]*)?\}'

INTERFACE_CHOICES = [
    ('agent', _('Zabbix agent')),
    ('agent_active', _('Zabbix agent (active checks only)')),
    ('snmp', 'SNMP'),
    ('ipmi', 'IPMI'),
    ('jmx', 'JMX'),
]


def https_only(value):
    """The API token must never travel unencrypted. Plain CharField instead of URLField: Django's URL check
    rejects internal host names without a top-level domain (https://zabbix)."""
    if not value:
        return
    parts = urlsplit(value)
    if parts.scheme.lower() != 'https' or not parts.hostname or parts.query or parts.fragment or ' ' in value:
        raise ValidationError(_('Only https:// URLs are allowed.'))


def link_base(value):
    """Base URL of this NetBox for links from Zabbix (no secrets go there, http is allowed for labs)."""
    if not value:
        return
    parts = urlsplit(value)
    if parts.scheme.lower() not in ('http', 'https') or not parts.hostname or parts.query or parts.fragment \
            or ' ' in value:
        raise ValidationError(_('Enter the base URL of NetBox, e.g. https://netbox.example.local'))


def env_name(value):
    """Only ZABBIX_* variables: otherwise the token field could point to any process secret
    (SECRET_KEY, DB password) and send it to the configured server."""
    if not re.fullmatch(rf'{ENV_PREFIX}[A-Z0-9_]+', value or ''):
        raise ValidationError(_('The variable name must start with %(p)s (A-Z, 0-9, _).') % {'p': ENV_PREFIX})


def macro_only(value):
    """SNMP secrets live in Zabbix: NetBox only stores the user macro that holds them."""
    if value and not re.fullmatch(MACRO_RE, value):
        raise ValidationError(_('Only a Zabbix user macro like {$SNMP_COMMUNITY} is allowed, never the secret '
                                'itself.'))


class ZabbixSettings(NetBoxModel):
    """Singleton (pk=1). The API token is never stored - only the name of the environment variable."""
    url = models.CharField(verbose_name=_('Zabbix URL'), max_length=200, blank=True, validators=[https_only],
                          help_text=_('Frontend URL, e.g. https://zabbix.example.local (without /api_jsonrpc.php)'))
    token_env = models.CharField(verbose_name=_('API token environment variable'), max_length=100,
                                 default='ZABBIX_API_TOKEN', validators=[env_name],
                                 help_text=_('Must start with ZABBIX_'))
    verify_tls = models.BooleanField(verbose_name=_('verify TLS'), default=True)
    ca_bundle = models.CharField(verbose_name=_('CA bundle path'), max_length=300, blank=True)
    timeout = models.PositiveIntegerField(verbose_name=_('timeout (s)'), default=30)
    netbox_url = models.CharField(verbose_name=_('NetBox URL'), max_length=200, blank=True, validators=[link_base],
                                  help_text=_('Base URL of this NetBox for the link in Zabbix, e.g. '
                                              'https://netbox.example.local. Empty: no link is set.'))
    last_sync = models.DateTimeField(verbose_name=_('last sync'), null=True, blank=True, editable=False)

    class Meta:
        verbose_name = _('Zabbix settings')
        verbose_name_plural = _('Zabbix settings')

    def __str__(self):
        return str(_('Zabbix settings'))

    def get_absolute_url(self):
        return reverse('plugins:netbox_zabbix:settings')

    @classmethod
    def load(cls):
        return cls.objects.get_or_create(pk=1)[0]

    @property
    def search_url(self):
        """Value of the global fallback macro {$NETBOX_URL} in Zabbix (GotoView: matching object, else search)."""
        return f"{self.netbox_url.rstrip('/')}{reverse('plugins:netbox_zabbix:goto')}?q=" if self.netbox_url else ''


class SNMPProfile(NetBoxModel):
    """SNMP connection data for SNMP interfaces. Secrets are Zabbix user macros only."""
    VERSION_CHOICES = [(1, 'SNMPv1'), (2, 'SNMPv2c'), (3, 'SNMPv3')]
    LEVEL_CHOICES = [(0, 'noAuthNoPriv'), (1, 'authNoPriv'), (2, 'authPriv')]
    AUTH_CHOICES = [(0, 'MD5'), (1, 'SHA1'), (2, 'SHA224'), (3, 'SHA256'), (4, 'SHA384'), (5, 'SHA512')]
    PRIV_CHOICES = [(0, 'DES'), (1, 'AES128'), (2, 'AES192'), (3, 'AES256'), (4, 'AES192C'), (5, 'AES256C')]

    name = models.CharField(verbose_name=_('name'), max_length=100, unique=True)
    version = models.PositiveSmallIntegerField(verbose_name=_('SNMP version'), choices=VERSION_CHOICES, default=2)
    port = models.PositiveIntegerField(verbose_name=_('port'), default=161)
    bulk = models.BooleanField(verbose_name=_('use bulk requests'), default=True)
    community = models.CharField(verbose_name=_('community'), max_length=255, blank=True, validators=[macro_only],
                                 help_text=_('SNMPv1/v2c: user macro, e.g. {$SNMP_COMMUNITY}'))
    security_name = models.CharField(verbose_name=_('security name'), max_length=64, blank=True)
    security_level = models.PositiveSmallIntegerField(verbose_name=_('security level'), choices=LEVEL_CHOICES,
                                                      default=0)
    auth_protocol = models.PositiveSmallIntegerField(verbose_name=_('authentication protocol'), choices=AUTH_CHOICES,
                                                     default=0)
    auth_passphrase = models.CharField(verbose_name=_('authentication passphrase'), max_length=255, blank=True,
                                       validators=[macro_only], help_text=_('User macro, e.g. {$SNMPV3_AUTH}'))
    priv_protocol = models.PositiveSmallIntegerField(verbose_name=_('privacy protocol'), choices=PRIV_CHOICES,
                                                     default=0)
    priv_passphrase = models.CharField(verbose_name=_('privacy passphrase'), max_length=255, blank=True,
                                       validators=[macro_only], help_text=_('User macro, e.g. {$SNMPV3_PRIV}'))
    context_name = models.CharField(verbose_name=_('context name'), max_length=255, blank=True)
    description = models.CharField(verbose_name=_('description'), max_length=200, blank=True)
    comments = models.TextField(verbose_name=_('comments'), blank=True)

    class Meta:
        ordering = ('name',)
        verbose_name = _('SNMP profile')
        verbose_name_plural = _('SNMP profiles')

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse('plugins:netbox_zabbix:snmpprofile', args=[self.pk])

    def clean(self):
        super().clean()
        if self.version in (1, 2) and not self.community:
            raise ValidationError({'community': _('SNMPv1/v2c needs a community macro.')})
        if self.version == 3:
            if not self.security_name:
                raise ValidationError({'security_name': _('SNMPv3 needs a security name.')})
            if self.security_level >= 1 and not self.auth_passphrase:
                raise ValidationError({'auth_passphrase': _('This security level needs an authentication passphrase.')})
            if self.security_level == 2 and not self.priv_passphrase:
                raise ValidationError({'priv_passphrase': _('authPriv needs a privacy passphrase.')})

    def details(self):
        """Zabbix interface 'details' (all values are strings in the Zabbix API)."""
        if self.version != 3:
            return {'version': str(self.version), 'bulk': '1' if self.bulk else '0', 'community': self.community}
        return {
            'version': '3', 'bulk': '1' if self.bulk else '0', 'securityname': self.security_name,
            'securitylevel': str(self.security_level), 'authprotocol': str(self.auth_protocol),
            'authpassphrase': self.auth_passphrase, 'privprotocol': str(self.priv_protocol),
            'privpassphrase': self.priv_passphrase, 'contextname': self.context_name,
        }


class MonitoringProfile(NetBoxModel):
    """Host groups, templates and connection type for a set of devices/VMs (by role and platform).
    The matching profile with the highest weight wins; no roles and no platforms = matches everything."""
    name = models.CharField(verbose_name=_('name'), max_length=100, unique=True)
    weight = models.PositiveSmallIntegerField(verbose_name=_('weight'), default=100,
                                              help_text=_('Higher weight wins when several profiles match'))
    roles = models.ManyToManyField(to='dcim.DeviceRole', blank=True, related_name='+', verbose_name=_('roles'))
    platforms = models.ManyToManyField(to='dcim.Platform', blank=True, related_name='+',
                                       verbose_name=_('platforms'))
    groupids = models.JSONField(verbose_name=_('host groups'), default=list, blank=True)
    templateids = models.JSONField(verbose_name=_('templates'), default=list, blank=True)
    interface_type = models.CharField(verbose_name=_('connection type'), max_length=12, choices=INTERFACE_CHOICES,
                                      default='agent')
    port = models.PositiveIntegerField(verbose_name=_('port'), null=True, blank=True,
                                       help_text=_('Empty: default port of the connection type'))
    snmp_profile = models.ForeignKey(to=SNMPProfile, on_delete=models.PROTECT, null=True, blank=True,
                                     related_name='monitoring_profiles', verbose_name=_('SNMP profile'))
    proxyid = models.CharField(verbose_name=_('proxy'), max_length=20, blank=True,
                               help_text=_('Empty: proxy setting in Zabbix is left unchanged'))
    description = models.CharField(verbose_name=_('description'), max_length=200, blank=True)
    comments = models.TextField(verbose_name=_('comments'), blank=True)

    class Meta:
        ordering = ('-weight', 'name')
        verbose_name = _('monitoring profile')
        verbose_name_plural = _('monitoring profiles')

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse('plugins:netbox_zabbix:monitoringprofile', args=[self.pk])

    def clean(self):
        super().clean()
        if not self.groupids:
            raise ValidationError({'groupids': _('Zabbix needs at least one host group.')})
        if self.interface_type == 'snmp' and not self.snmp_profile_id:
            raise ValidationError({'snmp_profile': _('SNMP needs an SNMP profile.')})


class ZabbixHost(models.Model):
    """Link between a Zabbix host and its NetBox device/VM, plus per-object overrides of the profile.
    With a target: sync overview. Without a target (Zabbix host unknown to NetBox): orphans."""
    STATE_CHOICES = [
        ('new', _('New')),
        ('pending', _('Changes pending')),
        ('ok', _('In sync')),
        ('error', _('Error')),
        ('orphan', _('Not linked')),
        ('suggested', _('Suggestion')),
        ('disabled', _('Disabled')),
    ]

    hostid = models.CharField(verbose_name=_('Zabbix host ID'), max_length=20, null=True, blank=True, unique=True)
    name = models.CharField(verbose_name=_('name'), max_length=255, blank=True)
    device = models.OneToOneField(to='dcim.Device', null=True, blank=True, on_delete=models.SET_NULL,
                                  related_name='zabbix_host')
    virtual_machine = models.OneToOneField(to='virtualization.VirtualMachine', null=True, blank=True,
                                           on_delete=models.SET_NULL, related_name='zabbix_host')

    # overrides; empty = value of the (matching or chosen) monitoring profile
    profile = models.ForeignKey(to=MonitoringProfile, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='hosts', verbose_name=_('monitoring profile'),
                                help_text=_('Empty: matching profile by role and platform'))
    groupids = models.JSONField(verbose_name=_('host groups'), null=True, blank=True)
    templateids = models.JSONField(verbose_name=_('templates'), null=True, blank=True)
    interface_type = models.CharField(verbose_name=_('connection type'), max_length=12, choices=INTERFACE_CHOICES,
                                      blank=True)
    port = models.PositiveIntegerField(verbose_name=_('port'), null=True, blank=True)
    snmp_profile = models.ForeignKey(to=SNMPProfile, on_delete=models.SET_NULL, null=True, blank=True,
                                     related_name='hosts', verbose_name=_('SNMP profile'))

    state = models.CharField(verbose_name=_('state'), max_length=10, choices=STATE_CHOICES, default='new')
    message = models.CharField(verbose_name=_('message'), max_length=500, blank=True)
    ignored = models.BooleanField(verbose_name=_('ignored'), default=False)
    data = models.JSONField(verbose_name=_('fetched host'), default=dict, blank=True, editable=False)
    changes = models.JSONField(verbose_name=_('pending changes'), default=list, blank=True, editable=False)
    suggested_device = models.ForeignKey(to='dcim.Device', null=True, blank=True, on_delete=models.SET_NULL,
                                         related_name='+')
    suggested_vm = models.ForeignKey(to='virtualization.VirtualMachine', null=True, blank=True,
                                     on_delete=models.SET_NULL, related_name='+')
    rejected = models.JSONField(verbose_name=_('rejected suggestions'), default=list, blank=True, editable=False)
    # the host belongs to NetBox (created or linked): disabled in Zabbix when the NetBox object is deleted
    managed = models.BooleanField(default=False, editable=False)
    # written once by a manual sync with permission checks: only these are updated by the daily run
    synced = models.BooleanField(verbose_name=_('trusted for the daily run'), default=False, editable=False)
    last_seen = models.DateTimeField(verbose_name=_('last seen'), null=True, blank=True)

    objects = RestrictedQuerySet.as_manager()

    class Meta:
        ordering = ('name',)
        verbose_name = _('Zabbix host')
        verbose_name_plural = _('Zabbix hosts')
        constraints = [models.CheckConstraint(
            condition=models.Q(device__isnull=True) | models.Q(virtual_machine__isnull=True),
            name='netbox_zabbix_zabbixhost_one_target')]

    def __str__(self):
        return self.name or str(self.target or self.hostid or self.pk)

    @property
    def target(self):
        return self.device or self.virtual_machine

    @property
    def suggestion(self):
        return self.suggested_device or self.suggested_vm

    @property
    def has_overrides(self):
        return any(v not in (None, '') for v in (self.profile_id, self.groupids, self.templateids,
                                                 self.interface_type, self.port, self.snmp_profile_id))
