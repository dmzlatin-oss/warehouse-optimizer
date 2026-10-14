"""Management command to import stock from Excel - FAST version."""
import os
from datetime import datetime
from django.conf import settings
from django.core.management.base import BaseCommand
from openpyxl import load_workbook
from apps.core.data_paths import resolve_data_path
from apps.stock.models import StockLevel
from apps.warehouses.models import Warehouse
from apps.nomenclature.models import SKU


def _ensure_readable_xlsx(file_path):
    """Если SharedStrings.xml в архиве с заглавной — вернуть нормализованную копию."""
    import zipfile as _zip
    with _zip.ZipFile(file_path, 'r') as z:
        names = z.namelist()
    has_lower = any(n == 'xl/sharedStrings.xml' for n in names)
    if has_lower:
        return file_path
    has_upper = any(n == 'xl/SharedStrings.xml' for n in names)
    if not has_upper:
        return file_path

    dest = file_path + '.normalized.xlsx'
    with _zip.ZipFile(file_path, 'r') as src:
        entries = [(item, src.read(item.filename)) for item in src.infolist()]
    with _zip.ZipFile(dest, 'w', _zip.ZIP_DEFLATED) as target:
        for info, data in entries:
            name = 'xl/sharedStrings.xml' if info.filename == 'xl/SharedStrings.xml' else info.filename
            if name != info.filename:
                info = _zip.ZipInfo(name, date_time=info.date_time)
                info.compress_type = _zip.ZIP_DEFLATED
                info.external_attr = info.external_attr
            if name.endswith('.xml') or name.endswith('.rels'):
                text = data.decode('utf-8')
                text = text.replace('SharedStrings.xml', 'sharedStrings.xml')
                data = text.encode('utf-8')
            target.writestr(info, data)
    return dest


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
        
        # Normalize archive if SharedStrings.xml has wrong case (openpyxl needs lowercase)
        file_path = _ensure_readable_xlsx(file_path)

        # Determine date range from file to replace only that period
        wb = load_workbook(file_path, read_only=True)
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

        self.stdout.write(self.style.SUCCESS(
            f'Imported: {created} records, {errors} errors'
        ))

