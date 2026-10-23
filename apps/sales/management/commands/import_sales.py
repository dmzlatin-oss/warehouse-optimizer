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


# The 1C export was reworked: the date column was renamed and the client column
# now carries the client NAME instead of its code. Both the old and the new
# names are accepted so an older file still imports.
DATE_COLUMNS = ('Период, день.Начало дня', 'Заказ клиента / Реализация.Дата')
CLIENT_COLUMNS = ('Клиент', 'Клиент.Код')
CHANNEL_COLUMNS = (
    'Заказ клиента / Реализация.Соглашение.АЛП канал сбыта',
    'Заказ клиента / Реализация.Соглашение.АЛП канал сбыта.Группа каналов сбыта',
)
ORDER_COLUMN = 'Заказ клиента / Реализация.Номер'
CODE_COLUMN = 'Номенклатура.Код обмена'

DATE_FORMATS = ('%d.%m.%Y %H:%M:%S', '%d.%m.%Y', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d')


def _pick(data, names, default=''):
    """First non-empty value among `names` (column renamed between exports)."""
    for name in names:
        value = data.get(name)
        if value not in (None, ''):
            return value
    return default


def _parse_date(value):
    """Date from an Excel cell (datetime) or a text cell in any known format."""
    if isinstance(value, datetime):
        return value.date()
    if hasattr(value, 'year') and not isinstance(value, str):
        return value
    if isinstance(value, str) and value:
        for fmt in DATE_FORMATS:
            try:
                return datetime.strptime(value, fmt).date()
            except ValueError:
                continue
    return None


class Command(BaseCommand):
    help = 'Import sales from Excel files'

    def add_arguments(self, parser):
        parser.add_argument('file_path', type=str, help='Path to sales Excel file (absolute, relative, or filename inside DATA_DIR)')
        parser.add_argument('--warehouse-id', type=int, help='Warehouse ID')
        parser.add_argument(
            '--purge', action='store_true',
            help='Delete ALL existing sales of the warehouse before importing '
                 '(not only the date range present in the file). Use for a full reload.'
        )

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
            # The warehouse is inferred from the FILE NAME. If the name is not
            # recognised we must STOP: falling back to Warehouse.objects.first()
            # silently writes one division's sales into an unrelated warehouse.
            filename = os.path.basename(file_path).lower()
            if 'balt' in filename or 'балт' in filename:
                warehouse = Warehouse.objects.filter(division__icontains='Балт').first()
            elif ('ekat' in filename or 'ekaterinburg' in filename
                  or 'екатеринбург' in filename):
                warehouse = Warehouse.objects.filter(division__icontains='Екатеринбург').first()
            else:
                self.stderr.write(self.style.ERROR(
                    f'Cannot determine the warehouse from the file name '
                    f'{os.path.basename(file_path)!r}. Pass --warehouse-id explicitly.'
                ))
                return
        
        if not warehouse:
            self.stderr.write(self.style.ERROR('Warehouse not found'))
            return
        
        self.stdout.write(f'  Using warehouse: {warehouse.name}')
        
        # Pre-cache SKU codes
        sku_cache = {}
        for sku in SKU.objects.all().only('id', 'exchange_code'):
            sku_cache[sku.exchange_code] = sku.id
        
        self.stdout.write(f'  Cached {len(sku_cache)} SKUs')

        # Normalize archive if SharedStrings.xml has wrong case (openpyxl needs lowercase)
        file_path = _ensure_readable_xlsx(file_path)

        wb = load_workbook(file_path, read_only=True)
        ws = wb.active

        # Find header row (may not be row 1 due to report metadata rows above)
        header_row_idx = None
        expected_keys = ('Заказ клиента / Реализация.Номер', 'Номенклатура.Код обмена')
        for row_idx, row in enumerate(ws.iter_rows(min_row=1, max_row=20, values_only=True), start=1):
            row_set = {str(v).strip() for v in row if v is not None}
            if all(k in row_set for k in expected_keys):
                header_row_idx = row_idx
                break

        if header_row_idx is None:
            self.stderr.write(self.style.ERROR(f'Header row not found in {os.path.basename(file_path)}'))
            wb.close()
            return

        headers = [cell.value for cell in next(ws.iter_rows(min_row=header_row_idx, max_row=header_row_idx))]

        # Collect all data rows in one pass (read-only worksheet iterators are single-use)
        all_rows = list(ws.iter_rows(min_row=header_row_idx + 1, values_only=True))
        wb.close()

        min_date = None
        max_date = None
        for row in all_rows:
            data = dict(zip(headers, row))
            d = _parse_date(_pick(data, DATE_COLUMNS))
            if d is None:
                continue
            if min_date is None or d < min_date:
                min_date = d
            if max_date is None or d > max_date:
                max_date = d

        if min_date and max_date:
            self.stdout.write(f'  Date range: {min_date} to {max_date}')
            if options.get('purge'):
                deleted, _ = SalesHistory.objects.filter(warehouse=warehouse).delete()
                self.stdout.write(
                    f'  PURGE: deleted ALL {deleted} existing records of {warehouse.name}'
                )
            else:
                deleted, _ = SalesHistory.objects.filter(
                    warehouse=warehouse,
                    date__gte=min_date,
                    date__lte=max_date
                ).delete()
                self.stdout.write(f'  Deleted {deleted} existing records for this range')
        else:
            # No parsable dates -> the delete step is skipped, and importing now
            # would APPEND duplicates on top of the existing rows. Abort instead.
            self.stderr.write(self.style.ERROR(
                'No parsable dates found — refusing to import (would duplicate data). '
                f'Checked columns: {DATE_COLUMNS}'
            ))
            return

        batch = []
        created = 0
        errors = 0
        batch_size = 5000

        for row in all_rows:
            try:
                data = dict(zip(headers, row))
                
                order_num = data.get(ORDER_COLUMN)
                if not order_num:
                    continue
                
                exchange_code_raw = data.get(CODE_COLUMN)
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
                
                date = _parse_date(_pick(data, DATE_COLUMNS))
                if date is None:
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
                    channel=str(_pick(data, CHANNEL_COLUMNS)),
                    # The new export carries the client NAME here (was the code).
                    client_code=str(_pick(data, CLIENT_COLUMNS)),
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
