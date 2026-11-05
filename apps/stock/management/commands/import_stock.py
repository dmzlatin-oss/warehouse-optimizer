"""Management command to import stock from Excel - FAST version."""
import os
from datetime import datetime
from django.conf import settings
from django.core.management.base import BaseCommand
from openpyxl import load_workbook
from apps.core.data_paths import resolve_data_path
from apps.core.xlsx_readable import discard_temp_copy
from apps.stock.models import StockLevel
from apps.warehouses.models import Warehouse
from apps.nomenclature.models import SKU


def _ensure_readable_xlsx(file_path):
    """See apps.core.xlsx_readable — the repacked copy goes to temp, not here."""
    from apps.core.xlsx_readable import ensure_readable_xlsx
    return ensure_readable_xlsx(file_path)


class Command(BaseCommand):
    help = 'Import stock levels from Excel files'

    def add_arguments(self, parser):
        parser.add_argument('file_path', type=str, help='Path to stock Excel file (absolute, relative, or filename inside DATA_DIR)')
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
        
        self.stdout.write(f'Importing stock from {file_path}...')
        
        # Normalize archive if SharedStrings.xml has wrong case (openpyxl needs
        # lowercase). The repacked copy goes to the temp directory, not here.
        readable_path = _ensure_readable_xlsx(file_path)

        # Determine division from the file (division_cod column), not from the
        # file name. The stock export carries a code per row; all rows of one
        # file belong to one division.
        division_cod = None
        wb0 = load_workbook(readable_path, read_only=True)
        ws0 = wb0.active
        hdr0 = [cell.value for cell in next(ws0.iter_rows(min_row=1, max_row=1))]
        for row in ws0.iter_rows(min_row=2, values_only=True):
            data0 = dict(zip(hdr0, row))
            v = data0.get('division_cod') or data0.get('division_code') or data0.get('division_id') or data0.get('division')
            if v not in (None, ''):
                try:
                    division_cod = int(v)
                except (ValueError, TypeError):
                    division_cod = v
                break
        wb0.close()

        if warehouse_id:
            warehouse = Warehouse.objects.get(id=warehouse_id)
        elif division_cod is not None:
            warehouse = Warehouse.objects.filter(division_id=division_cod).first()
            if not warehouse:
                # Fallback: match by division name via Division registry.
                div = Division.objects.filter(division_id=division_cod).first()
                if div:
                    warehouse = Warehouse.objects.filter(division=div.name).first()
        else:
            # Backward compat: infer from file name.
            filename = os.path.basename(file_path).lower()
            if 'balt' in filename:
                warehouse = Warehouse.objects.filter(division__icontains='Балт').first()
            elif 'ekaterinburg' in filename or 'екатеринбург' in filename:
                warehouse = Warehouse.objects.filter(division__icontains='Екатеринбург').first()
            else:
                warehouse = Warehouse.objects.first()

        if not warehouse:
            self.stderr.write(self.style.ERROR('Warehouse not found for this division'))
            return

        self.stdout.write(f'  Using warehouse: {warehouse.name}')

        # Pre-cache SKU codes
        sku_cache = {}
        for sku in SKU.objects.all().only('id', 'exchange_code'):
            sku_cache[sku.exchange_code] = sku.id

        # Determine date range from file to replace only that period
        wb = load_workbook(readable_path, read_only=True)
        ws = wb.active
        headers = [cell.value for cell in next(ws.iter_rows(min_row=1, max_row=1))]

        min_date = None
        max_date = None
        for row in ws.iter_rows(min_row=2, values_only=True):
            data = dict(zip(headers, row))
            date_str = data.get('day', '')
            if isinstance(date_str, datetime):
                d = date_str.date()
            elif isinstance(date_str, str) and date_str:
                try:
                    d = datetime.strptime(date_str, '%d.%m.%Y').date()
                except:
                    continue
            else:
                continue
            if min_date is None or d < min_date:
                min_date = d
            if max_date is None or d > max_date:
                max_date = d
        wb.close()

        if min_date and max_date:
            self.stdout.write(f'  Date range: {min_date} to {max_date}')
            deleted, _ = StockLevel.objects.filter(
                warehouse=warehouse,
                date__gte=min_date,
                date__lte=max_date
            ).delete()
            self.stdout.write(f'  Deleted {deleted} existing records for this range')

        wb = load_workbook(readable_path)
        ws = wb.active
        headers = [cell.value for cell in ws[1]]
        
        batch = []
        created = 0
        errors = 0
        batch_size = 5000
        
        for row in ws.iter_rows(min_row=2, values_only=True):
            try:
                data = dict(zip(headers, row))
                
                article = data.get('article')
                if not article:
                    continue
                
                try:
                    article_int = int(article)
                except (ValueError, TypeError):
                    errors += 1
                    continue
                
                sku_id = sku_cache.get(article_int)
                if not sku_id:
                    errors += 1
                    continue
                
                date_str = data.get('day', '')
                if isinstance(date_str, datetime):
                    date = date_str.date()
                elif isinstance(date_str, str) and date_str:
                    try:
                        date = datetime.strptime(date_str, '%d.%m.%Y').date()
                    except:
                        continue
                else:
                    continue
                
                stock_val = data.get('stock', 0) or 0
                
                batch.append(StockLevel(
                    warehouse=warehouse,
                    sku_id=sku_id,
                    date=date,
                    stock_quantity=float(stock_val),
                ))
                
                if len(batch) >= batch_size:
                    StockLevel.objects.bulk_create(batch, ignore_conflicts=True)
                    created += len(batch)
                    self.stdout.write(f'  Imported {created} records...')
                    batch = []
                    
            except Exception as e:
                errors += 1
                continue
        
        if batch:
            StockLevel.objects.bulk_create(batch, ignore_conflicts=True)
            created += len(batch)

        wb.close()
        discard_temp_copy(readable_path)

        self.stdout.write(self.style.SUCCESS(
            f'Imported: {created} records, {errors} errors'
        ))

