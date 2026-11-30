import django_filters
from django.db.models import Q

from netbox.filtersets import NetBoxModelFilterSet

from .models import MonitoringProfile, SNMPProfile, ZabbixHost


class SNMPProfileFilterSet(NetBoxModelFilterSet):
    class Meta:
        model = SNMPProfile
        fields = ('id', 'name', 'version')

    def search(self, queryset, name, value):
        return queryset.filter(Q(name__icontains=value) | Q(description__icontains=value)) if value.strip() else queryset


class MonitoringProfileFilterSet(NetBoxModelFilterSet):
    class Meta:
        model = MonitoringProfile
        fields = ('id', 'name', 'interface_type', 'snmp_profile_id')

    def search(self, queryset, name, value):
        return queryset.filter(Q(name__icontains=value) | Q(description__icontains=value)) if value.strip() else queryset


class ZabbixHostFilterSet(django_filters.FilterSet):
    q = django_filters.CharFilter(method='search')
    state = django_filters.MultipleChoiceFilter(choices=ZabbixHost.STATE_CHOICES)
    ignored = django_filters.BooleanFilter()

    class Meta:
        model = ZabbixHost
        fields = ('id', 'hostid', 'device_id', 'virtual_machine_id', 'profile_id')

    def search(self, queryset, name, value):
        if not value.strip():
            return queryset
        return queryset.filter(Q(name__icontains=value) | Q(hostid=value) | Q(device__name__icontains=value)
                               | Q(virtual_machine__name__icontains=value) | Q(data__name__icontains=value))
