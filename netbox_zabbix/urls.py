from django.urls import include, path

from utilities.urls import get_model_urls

from . import views

app_name = 'netbox_zabbix'

urlpatterns = (
    path('settings/', views.SettingsView.as_view(), name='settings'),
    path('settings/test/', views.TestConnectionView.as_view(), name='test_connection'),
    path('catalog/', views.CatalogView.as_view(), name='catalog'),

    path('snmp-profiles/', include(get_model_urls('netbox_zabbix', 'snmpprofile', detail=False))),
    path('snmp-profiles/<int:pk>/', include(get_model_urls('netbox_zabbix', 'snmpprofile'))),
    path('monitoring-profiles/', include(get_model_urls('netbox_zabbix', 'monitoringprofile', detail=False))),
    path('monitoring-profiles/<int:pk>/', include(get_model_urls('netbox_zabbix', 'monitoringprofile'))),

    # sync overview: NetBox objects and their Zabbix hosts
    path('sync/', views.SyncOverviewView.as_view(), name='zabbixhost_list'),
    path('sync/fetch/', views.FetchView.as_view(), name='fetch'),
    path('sync/bulk-sync/', views.BulkSyncView.as_view(), name='bulk_sync'),
    path('sync/bulk-ignore/', views.BulkIgnoreView.as_view(ignore=True), name='bulk_ignore'),
    path('sync/bulk-unignore/', views.BulkIgnoreView.as_view(ignore=False), name='bulk_unignore'),
    path('sync/<int:pk>/ignore/', views.ToggleIgnoreView.as_view(), name='toggle_ignore'),

    # orphans: Zabbix hosts without NetBox object
    path('orphans/', views.OrphanListView.as_view(), name='orphans'),
    path('orphans/<int:pk>/assign/', views.AssignView.as_view(), name='assign'),
    path('orphans/<int:pk>/reject/', views.RejectSuggestionView.as_view(), name='reject_suggestion'),

    path('goto/', views.GotoView.as_view(), name='goto'),
    path('config/<str:kind>/<int:pk>/', views.HostConfigView.as_view(), name='host_config'),
)
