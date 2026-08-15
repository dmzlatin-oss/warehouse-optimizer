import os
os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings.development'
import django
django.setup()
from apps.stock.models import StockLevel
from django.db.models import Min
from dateutil.relativedelta import relativedelta
from django.utils import timezone

cutoff = timezone.now().date() - relativedelta(months=12)
print(f'Cutoff: {cutoff}')

first_dates = StockLevel.objects.filter(
    stock_quantity__gt=0
).values('sku_id', 'warehouse__division').annotate(
    first_date=Min('date')
).order_by('first_date')

print(f'Total SKU/division combos: {first_dates.count()}')
print(f'First 5:')
for fd in first_dates[:5]:
    sku_id = fd['sku_id']
    div = fd['warehouse__division']
    fd_date = fd['first_date']
    print(f'  SKU {sku_id} ({div}): {fd_date}')

print(f'Last 5:')
for fd in first_dates.reverse()[:5]:
    sku_id = fd['sku_id']
    div = fd['warehouse__division']
    fd_date = fd['first_date']
    print(f'  SKU {sku_id} ({div}): {fd_date}')

new_count = first_dates.filter(first_date__gte=cutoff).count()
print(f'New products (first_date >= {cutoff}): {new_count}')
