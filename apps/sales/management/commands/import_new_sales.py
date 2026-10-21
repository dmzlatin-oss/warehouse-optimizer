"""Scan Data/Sales/ for new .xlsx files and import them with period-based replacement.

- Skips Excel temp files (~$...)
- For each file: determines warehouse, reads date range, deletes existing records
  for that warehouse + range, then imports
- Moves processed files to Data/Sales/processed/
- Lock-file prevents concurrent execution (Celery Beat + Task Scheduler safety)
"""
import os
import glob
import shutil
import time
from datetime import datetime
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.conf import settings


def resolve_data_dir():
    data_dir = os.environ.get('DATA_DIR') or getattr(settings, 'DATA_DIR', '')
    if data_dir and os.path.isdir(data_dir):
        sales_dir = os.path.join(data_dir, 'Sales')
        if os.path.isdir(sales_dir):
            return sales_dir
    return None


def acquire_lock(lock_path, force=False):
    """Cross-platform lock via O_CREAT|O_EXCL. Returns fd or None if locked."""
    if force:
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_RDWR)
            os.write(fd, f'forced:{time.time()}'.encode())
            return fd
        except Exception:
            return None
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_RDWR)
        os.write(fd, f'pid:{os.getpid()}:{time.time()}'.encode())
        return fd
    except FileExistsError:
        try:
            age = time.time() - os.path.getmtime(lock_path)
            if age > 3600:
                os.unlink(lock_path)
                fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_RDWR)
                os.write(fd, f'pid:{os.getpid()}:{time.time()}'.encode())
                return fd
        except Exception:
            pass
        return None


class Command(BaseCommand):
    help = 'Scan for new sales files and import them (period-based replacement)'

    def add_arguments(self, parser):
        parser.add_argument('--force', action='store_true', help='Ignore lock file')

    def handle(self, *args, **options):
        sales_dir = resolve_data_dir()
        if not sales_dir:
            self.stderr.write(self.style.ERROR('Sales data directory not found'))
            return

        lock_path = os.path.join(sales_dir, '.import_new_sales.lock')
        lock_fd = acquire_lock(lock_path, force=options['force'])
        if lock_fd is None:
            self.stderr.write('Another import_new_sales process is already running. Skipping.')
            return

        try:
            self.stdout.write(f'Scanning {sales_dir}...')
            files = sorted(glob.glob(os.path.join(sales_dir, '*.xlsx')))
            files = [f for f in files if not os.path.basename(f).startswith('~$')]
            processed_dir = os.path.join(sales_dir, 'processed')
            os.makedirs(processed_dir, exist_ok=True)
            for f in files:
                basename = os.path.basename(f)
                processed_path = os.path.join(processed_dir, basename)
                if os.path.exists(processed_path):
                    self.stdout.write(f'  {basename}: already processed, skipping')
                    continue
                self.stdout.write(f'Importing {basename}...')
                try:
                    from apps.sales.management.commands.import_sales import _ensure_readable_xlsx
                    # --warehouse-id is resolved inside import_sales from the file
                    # name; an unrecognised name now aborts instead of silently
                    # writing into Warehouse.objects.first().
                    call_command('import_sales', _ensure_readable_xlsx(f))
                    shutil.move(f, processed_path)
                    self.stdout.write(self.style.SUCCESS(f'  {basename}: done'))
                except Exception as e:
                    self.stderr.write(self.style.ERROR(f'  {basename}: FAILED — {e}'))
                    shutil.move(f, os.path.join(processed_dir, f'FAILED_{basename}'))
            self.stdout.write(self.style.SUCCESS('Sales import scan complete.'))
        finally:
            try:
                os.close(lock_fd)
                os.unlink(lock_path)
            except Exception:
                pass
