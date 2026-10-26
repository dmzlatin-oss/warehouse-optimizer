"""Scan the data folder for a new warehouse export and import it.

The warehouse file (Warehauses.xlsx) is OVERWRITTEN in place every day by the
exchange, so unlike sales and stock it is not moved to a `processed/` folder:
the file in DATA_DIR is always the current export, and importing it replaces
the warehouse/division contents.

- Looks for Warehauses.xlsx in DATA_DIR
- Skips Excel temp files (~$...)
- Lock file prevents concurrent execution (Celery Beat + manual button)
- Idempotent: import_warehouses matches by warehouse_id, so a repeated run
  is safe and never duplicates warehouses
"""
import glob
import os
import time

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand


def resolve_data_dir():
    data_dir = os.environ.get('DATA_DIR') or getattr(settings, 'DATA_DIR', '')
    if data_dir and os.path.isdir(data_dir):
        return data_dir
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


def find_warehouses_file(data_dir):
    """Return the newest Warehauses*.xlsx in the data folder, or None."""
    candidates = sorted(glob.glob(os.path.join(data_dir, 'Warehauses*.xlsx')))
    candidates = [f for f in candidates if not os.path.basename(f).startswith('~$')]
    candidates = [f for f in candidates if os.path.basename(f).lower() != 'warehauses.openpyxl.xlsx']
    if not candidates:
        return None
    return max(candidates, key=os.path.getmtime)


class Command(BaseCommand):
    help = 'Import the newest warehouse export from the data folder'

    def add_arguments(self, parser):
        parser.add_argument('--force', action='store_true', help='Ignore lock file')

    def handle(self, *args, **options):
        data_dir = resolve_data_dir()
        if not data_dir:
            self.stderr.write(self.style.ERROR('Data directory not found (DATA_DIR)'))
            return

        lock_path = os.path.join(data_dir, '.import_new_warehouses.lock')
        lock_fd = acquire_lock(lock_path, force=options['force'])
        if lock_fd is None:
            self.stderr.write('Another import_new_warehouses process is already running. Skipping.')
            return

        try:
            wf = find_warehouses_file(data_dir)
            if not wf:
                self.stderr.write(self.style.WARNING(
                    f'No Warehauses*.xlsx found in {data_dir} — nothing to import.'))
                return

            self.stdout.write(f'Importing warehouses from {os.path.basename(wf)}...')
            call_command('import_warehouses', wf)
            self.stdout.write(self.style.SUCCESS('Warehouses import complete.'))
        finally:
            try:
                os.close(lock_fd)
                os.unlink(lock_path)
            except Exception:
                pass
