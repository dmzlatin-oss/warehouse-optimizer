"""Management command to import sales from Excel - FAST version."""
import os
from datetime import datetime
from django.conf import settings
from django.core.management.base import BaseCommand
from openpyxl import load_workbook
from apps.core.data_paths import resolve_data_path
from apps.sales.models import SalesHistory
from apps.warehouses.models import Warehouse
from apps.nomenclature.models import SKU


class Command(BaseCommand):
    help = 'Import sales from Excel files'

    def add_arguments(self, parser):
        parser.add_argument('file_path', type=str, help='Path to sales Excel file (absolute, relative, or filename inside DATA_DIR)')
        parser.add_argument('--warehouse-id', type=int, help='Warehouse ID')

    def handle(self, *args, **options):
        raw_path = options['file_path']
        warehouse_id = options.get('warehouse_id')

        file_path = resolve_data_path(raw_path)

        if not file_path:
            self.stderr.write(self.style.ERROR(
                f'File not found: {raw_path} (also looked in DATA_DIR={getattr(settings, "DATA_DIR", "")})'
            ))
            return
        
        self.stdout.write(f'Importing sales from {file_path}...')
        
        if warehouse_id:
            warehouse = Warehouse.objects.get(id=warehouse_id)
        else:
            filename = os.path.basename(file_path).lower()
            if 'balt' in filename:
                warehouse = Warehouse.objects.filter(division__icontains='Балт').first()
            elif 'ekaterinburg' in filename or 'екатеринбург' in filename:
                warehouse = Warehouse.objects.filter(division__icontains='Екатеринбург').first()
            else:
                warehouse = Warehouse.objects.first()
        
        if not warehouse:
            self.stderr.write(self.style.ERROR('Warehouse not found'))
            return
        
        self.stdout.write(f'  Using warehouse: {warehouse.name}')
        
        # Pre-cache SKU codes
        sku_cache = {}
        for sku in SKU.objects.all().only('id', 'exchange_code'):
            sku_cache[sku.exchange_code] = sku.id
        
        self.stdout.write(f'  Cached {len(sku_cache)} SKUs')
        
        wb = load_workbook(file_path)
        ws = wb.active
        headers = [cell.value for cell in ws[1]]
        
        batch = []
        created = 0
        errors = 0
        batch_size = 5000
        
        for row in ws.iter_rows(min_row=2, values_only=True):
            try:
                data = dict(zip(headers, row))
                
                order_num = data.get('Заказ клиента / Реализация.Номер')
                if not order_num:
                    continue
                
                exchange_code_raw = data.get('Номенклатура.Код обмена')
                if not exchange_code_raw:
                    continue
                
                try:
                    exchange_code = int(exchange_code_raw)
                except (ValueError, TypeError):
                    errors += 1
                    continue
                
                sku_id = sku_cache.get(exchange_code)
                if not sku_id:
                    errors += 1
                    continue
                
                # Parse date
                date_str = data.get('Заказ клиента / Реализация.Дата', '')
                if isinstance(date_str, datetime):
                    date = date_str.date()
                elif isinstance(date_str, str) and date_str:
                    try:
                        date = datetime.strptime(date_str, '%d.%m.%Y %H:%M:%S').date()
                    except:
                        try:
                            date = datetime.strptime(date_str, '%d.%m.%Y').date()
                        except:
                            continue
                else:
                    continue
                
                qty = float(data.get('Количество', 0) or 0)
                rev = float(data.get('Выручка', 0) or 0)
                profit = float(data.get('Валовая прибыль', 0) or 0)
                
                if qty == 0 and rev == 0:
                    continue
                
                batch.append(SalesHistory(
                    warehouse=warehouse,
                    sku_id=sku_id,
                    order_number=str(order_num),
                    date=date,
                    channel=str(data.get('Заказ клиента / Реализация.Соглашение.АЛП канал сбыта.Группа каналов сбыта', '') or ''),
                    client_code=str(data.get('Клиент.Код', '') or ''),
                    quantity=qty,
                    revenue=rev,
                    gross_profit=profit,
                ))
                
                if len(batch) >= batch_size:
                    SalesHistory.objects.bulk_create(batch, ignore_conflicts=True)
                    created += len(batch)
                    self.stdout.write(f'  Imported {created} records...')
                    batch = []
                    
            except Exception as e:
                errors += 1
                continue
        
        if batch:
            SalesHistory.objects.bulk_create(batch, ignore_conflicts=True)
            created += len(batch)
        
        self.stdout.write(self.style.SUCCESS(
            f'Done! Imported: {created} records, {errors} errors'
        ))
