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


class Command(BaseCommand):
    help = 'Forward-fill missing stock days across the whole loaded history'

    def add_arguments(self, parser):
        parser.add_argument('--division', type=str, help='Limit to one division')

    def handle(self, *args, **options):
        div = options.get('division')
        if div:
            divisions = [div]
        else:
            divisions = list(
                StockLevel.objects.values_list('division', flat=True).distinct()
            )

        total_filled = 0
        for division in divisions:
            total_filled += self._fill_division(division)
        self.stdout.write(self.style.SUCCESS(f'Total forward-filled: {total_filled} records'))

    def _fill_division(self, division):
        # Drop previously auto-filled rows so new real data is not masked.
        deleted, _ = StockLevel.objects.filter(
            division=division, is_filled=True
        ).delete()

        skus = list(
            StockLevel.objects.filter(division=division)
            .values_list('sku_id', flat=True)
            .distinct()
        )

        filled = 0
        batch = []
        batch_size = 5000
        for sku_id in skus:
            recs = list(
                StockLevel.objects.filter(division=division, sku_id=sku_id)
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
                            division=division,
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
            f'  [{division}] deleted {deleted}, filled {filled}'
        )
        return filled
