"""Import warehouses from the 1C export (Warehauses.xlsx).

The export has four columns:
    warehouse_id | warehouse | division_id | division

WHY THIS IS NOT MATCHED BY NAME
1C keeps a renamed warehouse's OLD row alongside the new one, so one name can
appear with several ids (the user cleans these up on the 1C side, but the file
may still carry them). Names are also not unique: several warehouses can share
a name such as "Тех. склад (нет площадки отгрузки)". Matching by name would
therefore write one row's division into another row.

WHAT IS MATCHED, AND WHAT IS NOT
- Matching is by `warehouse_id` (the stable 1C key), with the NAME as a fallback
  for rows that predate the id column.
- `code` holds the 1C id verbatim, as the user requested (no prefix).
- When one name carries several ids, the HIGHEST id wins ("старые склады не
  актуальны, надо брать самый поздний код").
- `division` (string) is kept because the reporting SQL groups on it.
- `division_ref` is linked by `division_id`, not by the division's name.

TECHNICAL WAREHOUSES
"Тех. склад (нет площадки отгрузки)" and "Склад отдела технической поддержки
проектов" carry no business data and only pollute the list. The user removes
them from the 1C export, but the importer also skips them here as a safety net
(see is_technical()). They are reported, never created.

DUPLICATE REPORT
Every name that appears with more than one id is collected and reported. With
`--strict` the import aborts before writing anything and lists them, so a bad
export cannot silently produce wrong rows.

Rows missing from the file are reported but never deleted, because deleting a
warehouse cascades into its sales, stock and standards.
"""
import os
import sys
from collections import defaultdict

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from openpyxl import load_workbook

from apps.core.data_paths import resolve_data_path
from apps.core.xlsx_readable import ensure_readable_xlsx, discard_temp_copy
from apps.warehouses.models import Division, Warehouse


def is_technical(name):
    """True for warehouses that are technical scaffolding, not a real point.

    The user removes these from the 1C export; this is a safety net so a stale
    export cannot reintroduce them. Kept narrow on purpose: "Лесотехникума"
    contains "тех" but is a real store, so only unambiguous markers match.
    """
    n = str(name).lower()
    if 'нет площадки отгрузки' in n:
        return True
    if 'техподдержк' in n or 'технической поддержки' in n or 'отдела технической' in n:
        return True
    first = n.split(',')[0].split(' ')[0].rstrip('.').strip()
    if first in ('тех', 'технический'):
        return True
    return False


def read_export(file_path):
    """Return (rows, duplicates, skipped_tech) read from the 1C export."""
    readable = ensure_readable_xlsx(file_path)
    try:
        wb = load_workbook(readable, read_only=True)
        ws = wb.active
        all_rows = list(ws.iter_rows(values_only=True))
        wb.close()
    finally:
        discard_temp_copy(readable)

    if not all_rows:
        return [], {}, 0

    header = [str(c).strip().lower() if c is not None else '' for c in all_rows[0]]
    try:
        i_wid = header.index('warehouse_id')
        i_name = header.index('warehouse')
        i_did = header.index('division_id')
        i_div = header.index('division')
    except ValueError:
        raise CommandError(
            'Ожидались колонки warehouse_id, warehouse, division_id, division; '
            f'найдены: {header}'
        )

    rows = []
    seen = defaultdict(list)
    skipped_tech = 0
    for raw in all_rows[1:]:
        name = raw[i_name]
        if name is None or str(name).strip() == '':
            continue

        def as_int(v):
            try:
                return int(v) if v is not None and str(v).strip() != '' else None
            except (TypeError, ValueError):
                return None

        name = str(name)
        if is_technical(name):
            skipped_tech += 1
            continue

        wid = as_int(raw[i_wid])
        did = as_int(raw[i_did])
        rows.append({
            'warehouse_id': wid,
            'name': name,
            'division_id': did,
            'division': str(raw[i_div] or '').strip(),
        })
        if wid is not None:
            seen[name].append(wid)

    duplicates = {n: sorted(set(ids)) for n, ids in seen.items() if len(set(ids)) > 1}
    return rows, duplicates, skipped_tech


def pick_rows(rows):
    """Collapse to one row per warehouse, newest id per name.

    Returns (chosen, duplicates):
      chosen: {warehouse_id: row}  (or {('name', name): row} when the file has no id)
      duplicates: {name: [ids]}
    """
    by_name = defaultdict(list)
    for r in rows:
        by_name[r['name']].append(r)

    chosen = {}
    duplicates = {}
    for name, group in by_name.items():
        ids = [r['warehouse_id'] for r in group if r['warehouse_id'] is not None]
        if len(set(ids)) > 1:
            duplicates[name] = sorted(set(ids))
        with_id = [r for r in group if r['warehouse_id'] is not None]
        if with_id:
            best = max(with_id, key=lambda r: r['warehouse_id'])
            chosen[best['warehouse_id']] = best
        else:
            chosen[('name', name)] = group[0]
    return chosen, duplicates


class Command(BaseCommand):
    help = 'Импорт складов и подразделений из выгрузки 1С (Warehauses.xlsx)'

    def add_arguments(self, parser):
        parser.add_argument(
            'file_path', type=str,
            help='Путь к Warehauses.xlsx (абсолютный, относительный или имя в DATA_DIR)',
        )
        parser.add_argument(
            '--strict', action='store_true',
            help='Прервать импорт, если в выгрузке есть дубли наименований',
        )
        parser.add_argument(
            '--dry-run', action='store_true',
            help='Только показать, что будет сделано, ничего не записывать',
        )

    def handle(self, *args, **options):
        raw_path = options['file_path']
        file_path = resolve_data_path(raw_path)
        if not file_path:
            self.stderr.write(self.style.ERROR(
                f'Файл не найден: {raw_path} (DATA_DIR={getattr(settings, "DATA_DIR", "")})'
            ))
            return

        self.stdout.write(f'Импорт складов из {file_path}...')
        rows, duplicates, skipped_tech = read_export(file_path)
        chosen, duplicates = pick_rows(rows)

        by_id = {k: v for k, v in chosen.items() if isinstance(k, int)}
        self.stdout.write(f'  строк в файле: {len(rows) + skipped_tech}')
        self.stdout.write(f'  пропущено технических складов: {skipped_tech}')
        self.stdout.write(f'  уникальных складов (по ID): {len(by_id)}')
        self.stdout.write(f'  наименований с несколькими ID: {len(duplicates)}')

        if duplicates:
            self.stdout.write('')
            self.stdout.write(self.style.WARNING(
                '  ДУБЛИ НАИМЕНОВАНИЙ (актуальным считается самый поздний ID):'
            ))
            for name, ids in sorted(duplicates.items()):
                self.stdout.write(f'    {name[:60]}')
                self.stdout.write(f'        ID в файле: {ids}  ->  актуальный {max(ids)}')
            if options['strict']:
                self.stderr.write(self.style.ERROR(
                    'Импорт прерван (--strict): в выгрузке есть дубли наименований.'
                ))
                return

        div_plan = {}
        for r in chosen.values():
            if r['division_id'] is not None:
                div_plan.setdefault(r['division_id'], r['division'])

        if options['dry_run']:
            self.stdout.write('')
            self.stdout.write('РЕЖИМ ПРОСМОТРА — ничего не записано.')
            self.stdout.write(f'  подразделений: {len(div_plan)}')
            self.stdout.write(f'  складов: {len(by_id)}')
            return

        created = updated = 0
        with transaction.atomic():
            div_by_id = {}
            for did, dname in div_plan.items():
                obj = Division.objects.filter(division_id=did).first()
                if obj is None and dname:
                    obj = Division.objects.filter(name=dname).first()
                if obj is None:
                    obj = Division(name=dname or f'Подразделение {did}')
                obj.division_id = did
                if dname:
                    obj.name = dname
                obj.save()
                div_by_id[did] = obj

            for key, r in chosen.items():
                wid = r['warehouse_id']
                name = r['name']
                div_obj = div_by_id.get(r['division_id'])

                obj = None
                if wid is not None:
                    obj = Warehouse.objects.filter(warehouse_id=wid).first()
                if obj is None:
                    obj = Warehouse.objects.filter(name=name).first()

                fields = {
                    'name': name,
                    'division': r['division'] or (div_obj.name if div_obj else ''),
                    'division_id': r['division_id'],
                    'division_ref': div_obj,
                }
                # head_division is manual: only set default on create, never
                # overwrite on update (so re-import keeps user's choice).
                if obj is None:
                    fields['head_division'] = r['division'] or (div_obj.name if div_obj else '')
                    fields['head_division_ref'] = div_obj
                if wid is not None:
                    fields['warehouse_id'] = wid
                    fields['code'] = str(wid)

                if obj is None:
                    obj = Warehouse(**fields)
                    obj.save()
                    created += 1
                else:
                    for k, v in fields.items():
                        setattr(obj, k, v)
                    obj.save()
                    updated += 1

        self.stdout.write(self.style.SUCCESS(
            f'Готово. Создано: {created}, обновлено: {updated}, '
            f'подразделений: {len(div_plan)}'
        ))
