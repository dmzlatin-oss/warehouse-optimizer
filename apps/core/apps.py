from django.apps import AppConfig
from django.contrib import admin


class CoreConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.core'
    verbose_name = 'Ядро системы'

    def ready(self):
        import apps.core.sqlite_setup  # noqa
        # Restrict the Django admin to superusers only (not just is_staff),
        # so an ordinary warehouse user with staff flag cannot reach /admin/.
        admin.site.has_permission = (
            lambda request: bool(request.user.is_active and request.user.is_superuser)
        )

