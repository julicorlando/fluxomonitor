from django.apps import AppConfig

class NetcontrolConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'netcontrol'
    verbose_name = 'NetControl · Infraestrutura'

    def ready(self):
        from . import audit  # noqa: F401
