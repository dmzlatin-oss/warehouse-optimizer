"""Management command: forward-fill missing stock days across the whole loaded history.

For every warehouse (or a single --warehouse-id), for every SKU, fill gaps in the
date series between the first and the MAXIMUM loaded date, carrying the last known
stock quantity forward. Rows that are auto-filled are marked is_filled=True so they
can be distinguished from real imported data and re-filled on the next run.

Before filling, previously auto-filled rows (is_filled=True) are deleted so they do
not mask real data that arrived in later imports.
"""
from datetime import timedelta

from django.core.management.base import BaseCommand
from apps.stock.models import StockLevel
from apps.warehouses.models import Warehouse


class Command(BaseCommand):
    help = 'Forward-fill missing stock days across the whole loaded history'

    def add_arguments(self, parser):
        parser.add_argument('--warehouse-id', type=int, help='Limit to one warehouse')

    def handle(self, *args, **options):
        wh_id = options.get('warehouse_id')
        if wh_id:
            warehouses = Warehouse.objects.filter(id=wh_id)
        else:
            warehouses = Warehouse.objects.all()

        total_filled = 0
        for wh in warehouses:
            total_filled += self._fill_warehouse(wh)
        self.stdout.write(self.style.SUCCESS(f'Total forward-filled: {total_filled} records'))

    def _fill_warehouse(self, warehouse):
        # Drop previously auto-filled rows so new real data is not masked.
        deleted, _ = StockLevel.objects.filter(
            warehouse=warehouse, is_filled=True
        ).delete()

        skus = list(
            StockLevel.objects.filter(warehouse=warehouse)
            .values_list('sku_id', flat=True)
            .distinct()
        )

        filled = 0
        batch = []
        batch_size = 5000
        for sku_id in skus:
            recs = list(
                StockLevel.objects.filter(warehouse=warehouse, sku_id=sku_id)
                .order_by('date')
                .values('date', 'stock_quantity')
            )
            if len(recs) < 2:
                continue
            existing = {r['date']: float(r['stock_quantity']) for r in recs}
            min_date = recs[0]['date']
            max_date = recs[-1]['date']
            last_qty = 0.0
            current = min_date
            while current <= max_date:
                if current in existing:
                    last_qty = existing[current]
                else:
                    batch.append(
                        StockLevel(
                            warehouse=warehouse,
                            sku_id=sku_id,
                            date=current,
                            stock_quantity=last_qty,
                            is_filled=True,
                        )
                    )
                    filled += 1
                    if len(batch) >= batch_size:
                        StockLevel.objects.bulk_create(batch)
                        batch = []
                current += timedelta(days=1)
        if batch:
            StockLevel.objects.bulk_create(batch)
        self.stdout.write(
            f'  [{warehouse.name}] deleted {deleted}, filled {filled}'
        )
        return filled
