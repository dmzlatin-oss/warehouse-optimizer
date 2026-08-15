import os
os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings.development'
import django
django.setup()
from apps.core.models import SystemSetting

# Update new_product setting to months
obj, created = SystemSetting.objects.update_or_create(
    key='new_product_months', scope='global',
    defaults={'value': 12, 'description': 'Количество месяцев для определения новинки'}
)
print(f'new_product_months: {"created" if created else "updated"} = {obj.value}')

# Remove old setting if exists
SystemSetting.objects.filter(key='new_product_days', scope='global').delete()
print('Removed old new_product_days setting')
