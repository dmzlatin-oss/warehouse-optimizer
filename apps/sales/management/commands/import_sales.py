"""Import sales from Excel.

Warehouse is matched by the column INSIDE the file, not by the file name.
The 1C sales export carries the column:
    Заказ клиента / Реализация.Склад.Площадка отгрузки (Склады и магазины)
whose value is the warehouse display name. That name is matched against the
Warehouse registry (Warehouse.name) — the stable key, since the sales export
comes from a DIFFERENT 1C base than the warehouse export and has no warehouse
code of its own (or one that does not match).

DELETION is by the file's divisions over the file's date range. The export is
assumed to be a COMPLETE pull for its division(s), so the safe reload is:
delete every SalesHistory of those divisions within the file's date window,
then re-insert everything from the file. A partial pull would wipe the
divisions' other warehouses for that period, so a partial export is not a
supported input. --purge deletes the whole division regardless of dates.

Old behaviour (infer the warehouse from the file name with a balt/ekat
substring) is gone: it could not tell warehouses apart and silently wrote one
division's sales into an unrelated warehouse.
"""
import os
from datetime import datetime
from collections import defaultdict

from django.conf import settings
from django.core.management.base import BaseCommand
from openpyxl import load_workbook

from apps.core.data_paths import resolve_data_path
from apps.core.xlsx_readable import ensure_readable_xlsx, discard_temp_copy
from apps.sales.models import SalesHistory
from apps.warehouses.models import Warehouse
from apps.nomenclature.models import SKU


# Column names live here so a 1C column rename is a one-line fix. Both the old
# and the new names are accepted where a rename was observed.
DATE_COLUMNS = ('Период, день.Начало дня', 'Заказ клиента / Реализация.Дата', 'date')
CLIENT_COLUMNS = ('Клиент', 'Клиент.Код', 'customer')
CHANNEL_COLUMNS = (
    'Заказ клиента / Реализация.Соглашение.АЛП канал сбыта',
    'Заказ клиента / Реализация.Соглашение.АЛП канал сбыта.Группа каналов сбыта',
    'sale_channel',
)
ORDER_COLUMNS = ('Заказ клиента / Реализация.Номер', 'order_number')
CODE_COLUMNS = ('Номенклатура.Код обмена', 'nomenclature_code')
WAREHOUSE_COLUMNS = (
    'Заказ клиента / Реализация.Склад.Площадка отгрузки (Склады и магазины)',
    'warehouse',
)
QUANTITY_COLUMNS = ('Количество', 'quantity')
REVENUE_COLUMNS = ('Выручка', 'revenue')
PROFIT_COLUMNS = ('Валовая прибыль', 'gross_profit')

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
    help = 'Import sales from Excel files (warehouse matched by the file column)'

    def add_arguments(self, parser):
        parser.add_argument('file_path', type=str,
                            help='Path to sales Excel file (absolute, relative, or filename inside DATA_DIR)')
        parser.add_argument(
            '--purge', action='store_true',
            help='Delete ALL sales of the file\'s divisions (not only the file\'s date range) before importing. Use for a full reload.',
        )
        parser.add_argument(
            '--dry-run', action='store_true',
            help='Report what would be deleted and imported without writing anything.',
        )

    def handle(self, *args, **options):
        raw_path = options['file_path']
        file_path = resolve_data_path(raw_path)

        if not file_path:
            self.stderr.write(self.style.ERROR(
                f'File not found: {raw_path} (also looked in DATA_DIR={getattr(settings, "DATA_DIR", "")})'
            ))
            return

        self.stdout.write(f'Importing sales from {file_path}...')

        # Header is the first row; scan a few rows only in case of leading
        # metadata rows. The required columns must all be present.
        readable = ensure_readable_xlsx(file_path)
        wb = load_workbook(readable, read_only=True)
        ws = wb.active

        header_row_idx = None
        for row_idx, row in enumerate(ws.iter_rows(min_row=1, max_row=10, values_only=True), start=1):
            row_set = {str(v).strip() for v in row if v is not None}
            if any(c in row_set for c in WAREHOUSE_COLUMNS) and any(c in row_set for c in CODE_COLUMNS) and any(c in row_set for c in ORDER_COLUMNS):
                header_row_idx = row_idx
                break

        if header_row_idx is None:
            self.stderr.write(self.style.ERROR(
                f'Header row not found in {os.path.basename(file_path)} '
                f'(expected columns: {WAREHOUSE_COLUMN}, {ORDER_COLUMN}, {CODE_COLUMN})'
            ))
            wb.close()
            discard_temp_copy(readable)
            return

        headers = [cell.value for cell in next(ws.iter_rows(min_row=header_row_idx, max_row=header_row_idx))]
        all_rows = list(ws.iter_rows(min_row=header_row_idx + 1, values_only=True))
        wb.close()

        # Group rows by the warehouse named in the file and collect the date span.
        by_wh_name = defaultdict(list)
        dates = []
        for row in all_rows:
            data = dict(zip(headers, row))
            wh_name = _pick(data, WAREHOUSE_COLUMNS)
            if not wh_name:
                continue
            d = _parse_date(_pick(data, DATE_COLUMNS))
            if d is None:
                continue
            dates.append(d)
            by_wh_name[str(wh_name).strip()].append(data)

        if not by_wh_name:
            self.stderr.write(self.style.ERROR(
                'No rows with a warehouse and a parsable date. Checked columns: '
                f'{WAREHOUSE_COLUMN}, {DATE_COLUMNS}'
            ))
            discard_temp_copy(readable)
            return

        # Resolve every warehouse named in the file against the registry.
        missing = []
        wh_map = {}
        for name in by_wh_name:
            w = Warehouse.objects.filter(name=name).first()
            if w is None:
                missing.append(name)
            else:
                wh_map[name] = w

        if missing:
            self.stderr.write(self.style.ERROR(
                'Warehouse(s) named in the file are not in the registry '
                '(fix the warehouse export or the name):\n  '
                + '\n  '.join(missing)
            ))
            discard_temp_copy(readable)
            return

        divisions = sorted({w.division for w in wh_map.values()})
        min_date, max_date = min(dates), max(dates)

        if options['purge']:
            del_scope = 'ALL sales of the file\'s divisions'
            del_qs = SalesHistory.objects.filter(warehouse__division__in=divisions)
        else:
            del_scope = f'sales of the file\'s divisions in {min_date}..{max_date}'
            del_qs = SalesHistory.objects.filter(
                warehouse__division__in=divisions,
                date__gte=min_date, date__lte=max_date,
            )

        self.stdout.write(f'  Warehouses in file: {len(by_wh_name)}')
        for name, w in wh_map.items():
            self.stdout.write(f'    {name} -> {w.division} (id={w.id})')
        self.stdout.write(f'  Divisions: {divisions}')
        self.stdout.write(f'  Date range: {min_date} to {max_date}')
        to_delete = del_qs.count()
        self.stdout.write(f'  Will delete {del_scope}: {to_delete} existing records')

        if options['dry_run']:
            self.stdout.write(f'  [dry-run] would delete {to_delete} existing records')
        else:
            deleted, _ = del_qs.delete()
            self.stdout.write(f'  Deleted {deleted} existing records')

        # Pre-cache SKU codes.
        sku_cache = {}
        for sku in SKU.objects.all().only('id', 'exchange_code'):
            sku_cache[sku.exchange_code] = sku.id
        self.stdout.write(f'  Cached {len(sku_cache)} SKUs')

        # Build the load set once (shared by real run and dry-run) so the count
        # of rows that WILL be imported is reported accurately.
        batch = []
        created = 0
        errors = 0
        batch_size = 5000
        for name, rows in by_wh_name.items():
            warehouse = wh_map[name]
            for data in rows:
                try:
                    order_num = _pick(data, ORDER_COLUMNS)
                    if not order_num:
                        continue
                    exchange_code_raw = _pick(data, CODE_COLUMNS)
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
                    qty = float(_pick(data, QUANTITY_COLUMNS, 0) or 0)
                    rev = float(_pick(data, REVENUE_COLUMNS, 0) or 0)
                    profit = float(_pick(data, PROFIT_COLUMNS, 0) or 0)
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
                        if not options['dry_run']:
                            SalesHistory.objects.bulk_create(batch, ignore_conflicts=True)
                        created += len(batch)
                        if not options['dry_run']:
                            self.stdout.write(f'  Imported {created} records...')
                        batch = []
                except Exception:
                    errors += 1
                    continue

        if batch:
            if not options['dry_run']:
                SalesHistory.objects.bulk_create(batch, ignore_conflicts=True)
            created += len(batch)

        discard_temp_copy(readable)

        if options['dry_run']:
            self.stdout.write(self.style.SUCCESS(
                f'DRY RUN — nothing written. Would import {created} records, {errors} errors.'
            ))
            return

        self.stdout.write(self.style.SUCCESS(
            f'Done! Imported: {created} records, {errors} errors'
        ))
