from django.apps import AppConfig
from django.contrib import admin


class CoreConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.core'
    verbose_name = 'Ядро системы'

    def ready(self):
        self._register_celery_beat_schedules()
        import apps.core.sqlite_setup  # noqa
        # Restrict the Django admin to superusers only (not just is_staff),
        # so an ordinary warehouse user with staff flag cannot reach /admin/.
        admin.site.has_permission = (
            lambda request: bool(request.user.is_active and request.user.is_superuser)
        )

    @staticmethod
    def _register_celery_beat_schedules():
        """Создать расписания Celery Beat при старте, если их ещё нет."""
        try:
            from django_celery_beat.models import CrontabSchedule, PeriodicTask
        except ImportError:
            return

        def ensure_task(task_name, schedule_kwargs, description):
            crontab, _ = CrontabSchedule.objects.get_or_create(**schedule_kwargs)
            PeriodicTask.objects.get_or_create(
                name=task_name,
                defaults={
                    'task': task_name,
                    'crontab': crontab,
                    'enabled': True,
                    'description': description,
                },
            )

        ensure_task(
            'core.import_new_sales',
            {'minute': '0', 'hour': '3', 'day_of_week': '*', 'day_of_month': '*', 'month_of_year': '*'},
            'Автоматическая загрузка новых файлов продаж (ежедневно в 03:00)',
        )
        ensure_task(
            'core.import_new_stock',
            {'minute': '0', 'hour': '4', 'day_of_week': '*', 'day_of_month': '*', 'month_of_year': '*'},
            'Автоматическая загрузка новых файлов остатков (ежедневно в 04:00)',
        )
        ensure_task(
            'core.import_new_nomenclature',
            {'minute': '30', 'hour': '3', 'day_of_week': '*', 'day_of_month': '*', 'month_of_year': '*'},
            'Автоматическая загрузка справочника номенклатуры из ENS (ежедневно в 03:30)',
        )

