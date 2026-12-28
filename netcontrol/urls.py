from django.urls import path

from . import reports, views

urlpatterns = [
    path('', views.dashboard, name='netcontrol-dashboard'),
    path('topology.json', views.topology_json, name='netcontrol-topology'),
    path('devices/', views.devices, name='netcontrol-devices'),
    path('devices/new/', views.device_form, name='netcontrol-asset-create'),
    path('devices/<int:pk>/', views.device_detail, name='netcontrol-device'),
    path('devices/<int:pk>/edit/', views.device_form, name='netcontrol-device-edit'),
    path('devices/<int:pk>/ports/', views.critical_ports, name='netcontrol-ports'),
    path('agents/', views.agents, name='netcontrol-agents'),
    path('reports/', reports.report_page, name='netcontrol-reports'),
    path('equipamentos/novo/', views.legacy_create),
]
