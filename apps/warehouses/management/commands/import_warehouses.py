"""Management command to import warehouses from Warehauses.xlsx."""
import os
from django.conf import settings
from django.core.management.base import BaseCommand
from openpyxl import load_workbook
from apps.core.data_paths import resolve_data_path
from apps.warehouses.models import Warehouse


class Command(BaseCommand):
    help = 'Import warehouses from Warehauses.xlsx'

    def add_arguments(self, parser):
        parser.add_argument('file_path', type=str, help='Path to Warehauses.xlsx (absolute, relative, or filename inside DATA_DIR)')

    def handle(self, *args, **options):
        raw_path = options['file_path']
        file_path = resolve_data_path(raw_path)

        if not file_path:
            self.stderr.write(self.style.ERROR(
                f'File not found: {raw_path} (also looked in DATA_DIR={getattr(settings, "DATA_DIR", "")})'
            ))
            return
        
        self.stdout.write(f'Importing warehouses from {file_path}...')
        
        wb = load_workbook(file_path)
        ws = wb.active
        
        # Skip header
        rows = list(ws.iter_rows(min_row=2, values_only=True))
        
        created = 0
        updated = 0
        counter = 0
        
        for row in rows:
            warehouse_name, division = row[0], row[1]
            
            if not warehouse_name or not division:
                continue
            
            # Generate unique code using counter
            counter += 1
            code = f"WH-{counter:04d}"
            
            warehouse, was_created = Warehouse.objects.update_or_create(
                name=warehouse_name,
                defaults={
                    'code': code,
                    'division': division,
                }
            )
            
            if was_created:
                created += 1
            else:
                updated += 1
        
        self.stdout.write(self.style.SUCCESS(
            f'Successfully imported: {created} created, {updated} updated'
        ))
