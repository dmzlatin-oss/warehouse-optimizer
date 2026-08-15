import os
os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings.development'
import django
django.setup()

from apps.assortment.models import AssortmentTask
from apps.sales.models import SalesHistory
from apps.nomenclature.models import SKU

t = AssortmentTask.objects.get(id=23)
result_items = list(t.items.all().values_list('sku_id', flat=True)[:5])
print('Task SKU IDs:', result_items)

skus = SKU.objects.filter(id__in=result_items).values('id', 'exchange_code')
sku_list = list(skus)
print('SKU mapping:', sku_list)

for s in sku_list:
    sales_count = SalesHistory.objects.filter(sku__exchange_code=s['exchange_code']).count()
    print(f"  SKU {s['id']} (code {s['exchange_code']}): {sales_count} sales")

# Check SalesHistory SKU IDs
sales_skus = list(SalesHistory.objects.values_list('sku_id', flat=True).distinct()[:5])
print('SalesHistory SKU IDs:', sales_skus)

# Check if sales sku_id matches nomenclature id
for sid in sales_skus[:3]:
    try:
        sku = SKU.objects.get(id=sid)
        print(f"  Sales SKU {sid} -> exchange_code {sku.exchange_code}")
    except:
        print(f"  Sales SKU {sid} -> NOT FOUND in nomenclature")
