from django.contrib import admin
from django.shortcuts import redirect

from .models import CollectorAgent, Interface, NetworkAsset, NetworkIncident, NetworkLink, PollHistory, Site


class AdministratorOnly(admin.ModelAdmin):
    """O Django Admin não aplica escopo por empresa; operadores usam /netcontrol/."""
    def has_module_permission(self, request): return request.user.is_superuser
    def has_view_permission(self, request, obj=None): return request.user.is_superuser
    def has_add_permission(self, request): return request.user.is_superuser
    def has_change_permission(self, request, obj=None): return request.user.is_superuser
    def has_delete_permission(self, request, obj=None): return request.user.is_superuser


class ReadOnly(AdministratorOnly):
    def has_add_permission(self, request): return False
    def has_change_permission(self, request, obj=None): return False
    def has_delete_permission(self, request, obj=None): return False


@admin.register(Site)
class SiteAdmin(AdministratorOnly):
    list_display = ('name','description')

@admin.register(NetworkAsset)
class NetworkAssetAdmin(AdministratorOnly):
    # Address, protocol and credentials change together in /netcontrol/devices/.
    list_display = ('name','kind','ip','company','site','manufacturer','model','last_status','last_checked')
    list_filter = ('kind','company','site','protocol','enabled','last_status')
    search_fields = ('name','ip','mac','location','patrimony')
    fields = ('name','kind','company','site','mac','manufacturer','model','location','patrimony','criticality','enabled',
              'ip','protocol','collection_mode','last_status','last_checked','last_error')
    readonly_fields = ('ip','protocol','collection_mode','last_status','last_checked','last_error')
    def has_add_permission(self, request): return False

@admin.register(Interface)
class InterfaceAdmin(AdministratorOnly):
    list_display = ('asset','index','name','status','critical','vlan','speed_bps')
    list_filter = ('status','critical')
    search_fields = ('asset__name','name')

@admin.register(NetworkLink)
class NetworkLinkAdmin(AdministratorOnly):
    # The generic form mixes the ports of every device; /netcontrol/links/ replaces it.
    def changelist_view(self, request, extra_context=None): return redirect('netcontrol-links')
    def add_view(self, request, form_url='', extra_context=None): return redirect('netcontrol-link-create')
    def change_view(self, request, object_id, form_url='', extra_context=None):
        return redirect('netcontrol-link-edit', object_id) if object_id.isascii() and object_id.isdigit() else redirect('netcontrol-links')

@admin.register(PollHistory)
class PollHistoryAdmin(ReadOnly):
    list_display = ('asset','created_at','successful','detail')

@admin.register(NetworkIncident)
class NetworkIncidentAdmin(ReadOnly):
    list_display = ('asset','kind','interface','opened_at','resolved_at')
    list_filter = ('kind',)

@admin.register(CollectorAgent)
class CollectorAgentAdmin(ReadOnly):
    list_display = ('name','can_ingest','can_read','last_seen','version','queue_depth')
