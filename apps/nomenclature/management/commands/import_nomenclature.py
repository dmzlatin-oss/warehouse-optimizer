"""Management command to import nomenclature from ENS.xlsx - FAST version.

Re-import is idempotent: SKUs matched by `exchange_code` are UPDATED with the
new file values (not skipped), and genuinely new codes are CREATED. This keeps
downstream mappings (sales, stock, assortment) intact because the SKU `id`
never changes for an existing `exchange_code`.
"""
import os
from datetime import datetime
from django.conf import settings
from django.core.management.base import BaseCommand
from openpyxl import load_workbook
from apps.core.data_paths import resolve_data_path
from apps.core.xlsx_readable import (
    ensure_readable_xlsx, is_temp_copy, discard_temp_copy,
)
from apps.nomenclature.models import SKU, BusinessLine, ProductGroup


class Command(BaseCommand):
    help = 'Import nomenclature from ENS.xlsx (updates existing, creates new)'

    def add_arguments(self, parser):
        parser.add_argument('file_path', type=str, help='Path to ENS.xlsx (absolute, relative, or filename inside DATA_DIR)')

    def handle(self, *args, **options):
        raw_path = options['file_path']
        file_path = resolve_data_path(raw_path)

        if not file_path:
            self.stderr.write(self.style.ERROR(
                f'File not found: {raw_path} (also looked in DATA_DIR={getattr(settings, "DATA_DIR", "")})'
            ))
            return

        self.stdout.write(f'Importing nomenclature from {file_path}...')

        # Some exports store SharedStrings.xml with a capital S; openpyxl needs
        # lowercase. The repacked copy lives in temp and is removed below.
        readable_path = ensure_readable_xlsx(file_path)
        try:
            wb = load_workbook(readable_path)
            ws = wb.active
            headers = [cell.value for cell in ws[1]]

            # Pre-cache business lines and product groups
            bl_cache = {}
            pg_cache = {}

            def get_bl(name):
                if not name:
                    return None
                if name not in bl_cache:
                    bl, _ = BusinessLine.objects.get_or_create(name=name)
                    bl_cache[name] = bl
                return bl_cache[name]

            def get_pg(name, bl):
                if not name:
                    return None
                if name not in pg_cache:
                    pg, _ = ProductGroup.objects.get_or_create(name=name, defaults={'business_line': bl})
                    pg_cache[name] = pg
                return pg_cache[name]

            def parse_bool(val):
                return str(val).strip().lower() in ('да', 'yes', 'true', '1')

            # Build one row per exchange_code (dedupe within the file)
            file_rows = {}
            skipped_dup_in_file = 0
            for row in ws.iter_rows(min_row=2, values_only=True):
                data = dict(zip(headers, row))
                exchange_code = data.get('exchange_code')
                if not exchange_code:
                    continue
                try:
                    code = int(exchange_code)
                except (ValueError, TypeError):
                    continue
                if code in file_rows:
                    skipped_dup_in_file += 1
                    continue
                file_rows[code] = data

            # Load existing SKUs once, keyed by exchange_code (preserves their id)
            existing = {s.exchange_code: s for s in SKU.objects.all()}

            to_create = []
            to_update = []
            created = 0
            updated = 0

            for code, data in file_rows.items():
                bl = get_bl(data.get('business_line')) if data.get('business_line') else None
                pg = get_pg(data.get('product_group'), bl) if data.get('product_group') else None

                try:
                    year = int(data['collection_year']) if data.get('collection_year') else None
                except (ValueError, TypeError):
                    year = None

                try:
                    sps = float(data['standard_package_size']) if data.get('standard_package_size') else None
                except (ValueError, TypeError):
                    sps = None

                try:
                    bps = float(data['box_package_size']) if data.get('box_package_size') else None
                except (ValueError, TypeError):
                    bps = None

                # start_of_sales_date arrives as a real date from Excel, but a text
                # cell ("19.10.2025" / "2025-10-19") is also accepted so a manually
                # edited export does not silently lose the value.
                sos_raw = data.get('start_of_sales_date')
                sos = None
                if sos_raw:
                    if hasattr(sos_raw, 'date'):
                        sos = sos_raw.date()
                    elif hasattr(sos_raw, 'year') and not isinstance(sos_raw, str):
                        sos = sos_raw
                    else:
                        _s = str(sos_raw).strip()
                        for _fmt in ('%Y-%m-%d', '%d.%m.%Y', '%d/%m/%Y', '%Y-%m-%d %H:%M:%S'):
                            try:
                                sos = datetime.strptime(_s, _fmt).date()
                                break
                            except ValueError:
                                continue

                fields = dict(
                    article=str(data.get('article', '') or ''),
                    name=str(data.get('article_name', '') or ''),
                    business_line=bl,
                    collection=str(data.get('collection', '') or ''),
                    series=str(data.get('series', '') or ''),
                    size=str(data.get('size', '') or ''),
                    price_segment=str(data.get('price_sigment', '') or ''),
                    shipping_place=str(data.get('shipping_place', '') or ''),
                    collection_year=year,
                    product_group=pg,
                    package_type=str(data.get('package_type', '') or ''),
                    standard_package_size=sps,
                    box_package_size=bps,
                    unit_of_measure=str(data.get('unit_of_measure', '') or ''),
                    unit_of_measure_ax=str(data.get('ОсновнаяЕдиницаАХ1', '') or ''),
                    colour=str(data.get('colour', '') or ''),
                    surface_type=str(data.get('surface_type', '') or ''),
                    is_active=parse_bool(data.get('active_article', 'Нет')),
                    allowed_shipment_in_boxes=parse_bool(data.get('Allowed_shipment_in_boxes', 'Нет')),
                    flagship_collection=parse_bool(data.get('flagship_collection', 'Нет')),
                    discontinued=parse_bool(data.get('discontinued', 'Да')),
                    made_to_order=parse_bool(data.get('made_to_order', 'Нет')),
                    start_of_sales_date=sos,
                )

                if code in existing:
                    inst = existing[code]
                    for k, v in fields.items():
                        setattr(inst, k, v)
                    to_update.append(inst)
                    updated += 1
                else:
                    to_create.append(SKU(exchange_code=code, **fields))
                    created += 1

            if to_create:
                SKU.objects.bulk_create(to_create, batch_size=5000)
            if to_update:
                update_fields = list(fields.keys())
                SKU.objects.bulk_update(to_update, update_fields, batch_size=5000)

            # Sync unit-of-measure rounding settings: ensure every unit seen in the
            # freshly loaded nomenclature has a UnitRoundingSetting row (default
            # round=False). Existing rows (with their chosen checkbox) are kept, so
            # old preferences are never lost and new units start unchecked.
            from apps.nomenclature.models import UnitRoundingSetting
            seen_units = set(
                SKU.objects.values_list('unit_of_measure', flat=True).distinct()
            )
            seen_units.discard('')
            seen_units.discard(None)
            existing_units = set(
                UnitRoundingSetting.objects.values_list('unit', flat=True)
            )
            new_units = [u for u in seen_units if u not in existing_units]
            if new_units:
                UnitRoundingSetting.objects.bulk_create(
                    [UnitRoundingSetting(unit=u) for u in new_units],
                    batch_size=5000,
                    ignore_conflicts=True,
                )

            total = SKU.objects.count()
            self.stdout.write(self.style.SUCCESS(
                f'Done! Created {created}, updated {updated}, '
                f'skipped duplicates in file {skipped_dup_in_file}. Total SKUs: {total}'
            ))
        finally:
            wb.close()
            discard_temp_copy(readable_path)
