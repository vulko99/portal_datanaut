from django.apps import AppConfig


class PortalConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'portal'

    def ready(self):
        from . import auth_views  # noqa: F401  (signal receivers)
        from . import security_log  # noqa: F401  (sign-in history)
