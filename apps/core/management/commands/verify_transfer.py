"""Quality control for the SQLite -> PostgreSQL transfer.

Compares the TARGET (PostgreSQL) against the baseline captured from SQLite
before the migration: row counts for every table plus a content hash over the
business-critical norms table. Reports per-table deltas and foreign-key orphans.

Usage (target must be selected with DATABASE_URL):
    DATABASE_URL=postgres://... python manage.py transfer_data_to_postgres --verify C:/tmp/wh_baseline.json
"""
import os
import sys
import json
import hashlib
import decimal
import datetime

from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.apps import apps


def norm(v):
    """Normalise a value so SQLite and PostgreSQL produce the SAME token.

    The same number is represented differently by the two engines: PostgreSQL
    returns Decimal('26.6700') where SQLite gives float 26.67, and NULL comes back
    as None from one and '' from the other. Both sides must therefore reduce a
    value to the identical STRING, not merely to an equal number, because the
    result is hashed. Keeping this in sync with
    transfer_data_to_postgres.do_capture_baseline is what makes the comparison
    meaningful.
    """
    if v is None or v == '':
        return 'None'
    if isinstance(v, decimal.Decimal):
        if v.is_nan():
            return 'NaN'
        v = float(v)
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, (int, float)):
        f = float(v)
        return 'NaN' if f != f else f'{round(f, 6):.6f}'
    if isinstance(v, (datetime.datetime, datetime.date)):
        return v.isoformat()
    return str(v)


class Command(BaseCommand):
    help = 'Verify transferred data against the SQLite baseline.'

    def add_arguments(self, parser):
        parser.add_argument('--baseline', required=True,
                            help='JSON file written by the baseline capture step.')

    def handle(self, *args, **options):
        path = options['baseline']
        if not os.path.exists(path):
            raise CommandError(f'Baseline not found: {path}')
        with open(path, encoding='utf-8') as fh:
            base = json.load(fh)

        if connection.vendor == 'sqlite':
            raise CommandError(
                'Target is SQLite. Set DATABASE_URL to the PostgreSQL URL so the '
                'comparison is made against the migrated database.')

        expected_hash = base.pop('_standards_hash', None)
        base.pop('_tasks', None)
        base_rows = base.pop('_standards_rows', None)

        self.stdout.write(f'Comparing {connection.settings_dict["NAME"]} against baseline\n')

        # 1) row counts per table
        mismatches = []
        missing = []
        for table, expected in sorted(base.items()):
            with connection.cursor() as cur:
                cur.execute('SELECT COUNT(*) FROM "%s"' % table)
                actual = cur.fetchone()[0]
            flag = 'OK ' if actual == expected else 'DIFF'
            if actual != expected:
                mismatches.append((table, expected, actual))
            if actual == 0 and expected:
                missing.append(table)
            if actual != expected or expected > 10000:
                self.stdout.write(f'  {flag} {table:48s} expected={expected:>9,} actual={actual:>9,}')

        # 2) content hash over the norms table (the numbers the business relies on)
        hash_now = None
        if expected_hash:
            h = hashlib.sha256()
            with connection.cursor() as cur:
                cur.execute('SELECT id, sku_id, forecast_model, safety_stock, '
                            'reorder_point, max_stock '
                            'FROM storage_standards_assortmentstandard ORDER BY id')
                for row in cur.fetchall():
                    h.update('|'.join(str(norm(x)) for x in row).encode())
            hash_now = h.hexdigest()
            self.stdout.write(f'\n  norms hash expected {expected_hash[:32]}')
            self.stdout.write(f'  norms hash actual   {hash_now[:32]}')
            self.stdout.write('  norms hash          ' + ('MATCH' if hash_now == expected_hash else 'MISMATCH'))

        # 3) orphaned foreign keys = broken references = broken data
        self.stdout.write('\nChecking referential integrity...')
        orphans = []
        for model in apps.get_models():
            for f in model._meta.fields:
                if not f.is_relation or f.null:
                    continue
                related = f.related_model
                if related is None or related._meta.db_table == model._meta.db_table:
                    continue
                col = f.column
                rcol = related._meta.pk.column
                if model._meta.db_table not in base or related._meta.db_table not in base:
                    continue
                with connection.cursor() as cur:
                    cur.execute(
                        f'SELECT COUNT(*) FROM "{model._meta.db_table}" m '
                        f'LEFT JOIN "{related._meta.db_table}" r '
                        f'ON m."{col}" = r."{rcol}" '
                        f'WHERE m."{col}" IS NOT NULL AND r."{rcol}" IS NULL')
                    n = cur.fetchone()[0]
                if n:
                    orphans.append((model._meta.db_table, col, n))
                    self.stdout.write(self.style.ERROR(
                        f'  ORPHANS {model._meta.db_table}.{col} -> '
                        f'{related._meta.db_table}: {n:,}'))

        # 4) serial sequences must sit above MAX(id), otherwise the first insert
        #    after a transfer collides with an existing primary key.
        self.stdout.write('\nChecking sequence alignment...')
        seq_problems = []
        with connection.cursor() as cur:
            cur.execute("""
                SELECT c.relname FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE c.relkind = 'S' AND n.nspname = current_schema()
            """)
            for (seqname,) in cur.fetchall():
                table = seqname.rsplit('_id_seq', 1)[0]
                cur.execute('SELECT to_regclass(%s)', [table])
                if cur.fetchone()[0] is None:
                    continue
                cur.execute(f'SELECT COALESCE(MAX(id),0) FROM "{table}"')
                maxid = cur.fetchone()[0] or 0
                if maxid == 0:
                    continue
                cur.execute(
                    'SELECT COALESCE(last_value,0) FROM pg_sequences '
                    'WHERE sequencename = %s', [seqname])
                row = cur.fetchone()
                last = row[0] if row else 0
                if last < maxid:
                    seq_problems.append((table, maxid, last))
                    self.stdout.write(self.style.ERROR(
                        f'  SEQ {table}: max_id={maxid:,} but sequence at {last:,}'
                        f' -> new records will fail with a duplicate key'))
        if not seq_problems:
            self.stdout.write(self.style.SUCCESS('  all sequences are ahead of their data'))

        # verdict
        ok = ((not mismatches) and (not missing) and (not orphans)
              and (not seq_problems)
              and (hash_now is None or hash_now == expected_hash))

        self.stdout.write('\n' + '=' * 62)
        if mismatches:
            self.stdout.write(self.style.ERROR(f'Row-count differences: {len(mismatches)}'))
            for t, e, a in mismatches:
                self.stdout.write(f'  {t}: expected {e:,} got {a:,} (delta {a - e:+,})')
        else:
            self.stdout.write(self.style.SUCCESS('Row counts match for every table'))
        if missing:
            self.stdout.write(self.style.ERROR(f'Empty but expected non-empty: {missing}'))
        if orphans:
            self.stdout.write(self.style.ERROR(f'Broken foreign keys in {len(orphans)} column(s)'))
        if seq_problems:
            self.stdout.write(self.style.ERROR(f'Out-of-sync sequences: {len(seq_problems)}'))
        else:
            self.stdout.write(self.style.SUCCESS('No orphaned foreign keys'))
        self.stdout.write('RESULT: ' + ('PASS' if ok else 'FAIL'))
        if not ok:
            raise CommandError('Verification failed - see the differences above.')