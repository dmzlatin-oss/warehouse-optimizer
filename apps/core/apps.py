from django.apps import AppConfig
from django.contrib import admin


class CoreConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.core'
    verbose_name = 'Ядро системы'

    def ready(self):
        self._register_celery_beat_schedules()
        self._register_celery_config_check()
        import apps.core.sqlite_setup  # noqa
        # Restrict the Django admin to superusers only (not just is_staff),
        # so an ordinary warehouse user with staff flag cannot reach /admin/.
        admin.site.has_permission = (
            lambda request: bool(request.user.is_active and request.user.is_superuser)
        )

    @staticmethod
    def _register_celery_beat_schedules():
        """Создать расписания Celery Beat при старте, если их ещё нет.

        Расписания живут в БД, поэтому это допустимо только когда таблицы
        django-celery-beat уже существуют. `AppConfig.ready()` вызывается при
        ЛЮБОЙ management-команде (`collectstatic`, `check --deploy`,
        `migrate --plan` и т.д.), а на этапе сборки Docker-образа БД ещё нет —
        без этой проверки `docker build` падает с `OperationalError: no such
        table: django_celery_beat_crontabschedule`.
        """
        try:
            from django_celery_beat.models import CrontabSchedule, PeriodicTask
        except ImportError:
            return

        try:
            from django.db import connection

            if 'django_celery_beat_crontabschedule' not in connection.introspection.table_names():
                # База ещё не мигрирована (например, фаза сборки образа).
                # Расписания будут созданы при первом старте с готовой схемой.
                return
        except Exception:
            # Нет соединения/схемы — не блокируем запуск приложения.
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
        ensure_task(
            'core.import_new_warehouses',
            {'minute': '45', 'hour': '3', 'day_of_week': '*', 'day_of_month': '*', 'month_of_year': '*'},
            'Автоматическая загрузка справочника складов и подразделений (ежедневно в 03:45)',
        )

    @staticmethod
    def _register_celery_config_check():
        """Surface the eager+broker contradiction at `manage.py check` time."""
        try:
            from django.core.checks import register, Warning
            from config.settings.base import celery_config_check
        except ImportError:
            return
        register(celery_config_check, 'celery')

