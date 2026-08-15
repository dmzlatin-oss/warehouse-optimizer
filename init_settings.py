import os
os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings.development'
import django
django.setup()
from apps.core.models import SystemSetting

defaults = [
    ('abc_threshold_a', 80, 'ABC: порог группы А (%)'),
    ('abc_threshold_b', 95, 'ABC: порог группы Б (%)'),
    ('new_product_days', 90, 'Количество дней для определения новинки'),
    ('service_level', 95, 'Уровень сервиса по умолчанию (%)'),
    ('lead_time_days', 21, 'Lead Time по умолчанию (дни)'),
    ('coverage_period_days', 45, 'Период покрытия по умолчанию (дни)'),
]

for key, value, desc in defaults:
    obj, created = SystemSetting.objects.get_or_create(
        key=key, scope='global',
        defaults={'value': value, 'description': desc}
    )
    status = 'created' if created else 'exists'
    print(f'{key}: {status} = {obj.value}')
