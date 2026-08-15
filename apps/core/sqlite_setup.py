from django.db.backends.signals import connection_created


def setup_sqlite_wal(sender, connection, **kwargs):
    """Enable WAL mode for SQLite to improve concurrent access."""
    if connection.vendor == 'sqlite':
        cursor = connection.cursor()
        cursor.execute('PRAGMA journal_mode=WAL')
        cursor.execute('PRAGMA busy_timeout=30000')


# Connect signal
connection_created.connect(setup_sqlite_wal)
