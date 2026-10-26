import os
from celery import Celery
from celery.schedules import crontab

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.development')

app = Celery('warehouse_optimizer')
app.config_from_object('django.conf:settings', namespace='CELERY')
app.autodiscover_tasks()


@app.task(name='core.import_new_sales')
def import_new_sales_task():
    """Запуск автоматической загрузки новых файлов продаж."""
    from django.core.management import call_command
    call_command('import_new_sales')


@app.task(name='core.import_new_stock')
def import_new_stock_task():
    """Запуск автоматической загрузки новых файлов остатков."""
    from django.core.management import call_command
    call_command('import_new_stock')


@app.task(name='core.import_new_nomenclature')
def import_new_nomenclature_task():
    """Запуск автоматической загрузки справочника номенклатуры (ENS)."""
    from django.core.management import call_command
    call_command('import_new_nomenclature')


@app.task(name='core.import_new_warehouses')
def import_new_warehouses_task():
    """Запуск автоматической загрузки справочника складов и подразделений."""
    from django.core.management import call_command
    call_command('import_warehouses')


# Начальные значения расписаний (переопределяются в Django admin через django-celery-beat)
app.conf.beat_schedule = {
    'import-new-sales-daily': {
        'task': 'core.import_new_sales',
        'schedule': crontab(hour=3, minute=0),
    },
    'import-new-stock-daily': {
        'task': 'core.import_new_stock',
        'schedule': crontab(hour=4, minute=0),
    },
    'import-new-nomenclature-daily': {
        'task': 'core.import_new_nomenclature',
        'schedule': crontab(hour=3, minute=30),
    },
    'import-new-warehouses-daily': {
        'task': 'core.import_new_warehouses',
        'schedule': crontab(hour=3, minute=45),
    },
}
