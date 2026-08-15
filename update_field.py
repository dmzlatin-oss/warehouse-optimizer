import os
os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings.development'
import django
django.setup()

from openpyxl import load_workbook
from apps.nomenclature.models import SKU

file_path = r'E:\Docker_files\docs\Warehouse optimization (mimo)\Data\ENS.xlsx'
wb = load_workbook(file_path)
ws = wb.active
headers = [cell.value for cell in ws[1]]

updated = 0
for row in ws.iter_rows(min_row=2, values_only=True):
    data = dict(zip(headers, row))
    code = data.get('exchange_code')
    if not code:
        continue
    
    allowed = str(data.get('Allowed_shipment_in_boxes', '')).strip().lower() in ('да', 'yes', 'true', '1')
    
    SKU.objects.filter(exchange_code=int(code)).update(allowed_shipment_in_boxes=allowed)
    updated += 1

print(f'Updated {updated} SKUs')
