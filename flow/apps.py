from django.apps import AppConfig
class FlowConfig(AppConfig):
    name='flow'
    def ready(self):
        from django.contrib import admin
        from . import audit,login_guard
        admin.site.login_form=login_guard.GuardedAdminForm
