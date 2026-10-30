import os
from pathlib import Path

# Load a local .env file (if present) into the process environment BEFORE any
# setting reads os.environ. Real environment variables always win, so system /
# container configuration is not silently overridden by the file. Without this,
# the .env described in DEPLOY.md was never actually read by the app.
try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent.parent / '.env', override=False)
except Exception:  # pragma: no cover - dotenv is optional
    pass

BASE_DIR = Path(__file__).resolve().parent.parent.parent

# Secret key: prefer an environment-provided value (set DJANGO_SECRET_KEY in
# production/.env). The fallback below is DEV-ONLY and must never be used in
# production — rotate it and keep it out of version control.
SECRET_KEY = os.environ.get(
    'DJANGO_SECRET_KEY',
    'JluxoabnukzbcVejLLGUBJtSeIhW0BwoNv0inKSQSUZhsSIlteFtZg1314s7sMmd9Eg',
)
DEBUG = False
ALLOWED_HOSTS = [h.strip() for h in os.environ.get(
    'ALLOWED_HOSTS',
    'localhost,127.0.0.1,0.0.0.0'
).split(',') if h.strip()]

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    # Third party
    'corsheaders',
    'django_filters',
    'django_tables2',
    'django_bootstrap5',
    'django_celery_beat',
    'django_celery_results',
    # Apps
    'apps.core',
    'apps.warehouses',
    'apps.nomenclature',
    'apps.sales',
    'apps.stock',
    'apps.assortment',
    'apps.storage_standards',
    'apps.notifications',
    'apps.exports',
    'apps.analytics',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'corsheaders.middleware.CorsMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'apps.core.middleware.WarehouseContextMiddleware',
    'apps.core.middleware.NoCacheHtmlMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'apps.core.context_processors.warehouse_context',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

# Database selection: SQLite by default (dev / single-user), PostgreSQL when
# DATABASE_URL is present (production / concurrent users). Set DATABASE_URL in
# the environment (or .env) to switch engines without editing code — e.g.
#   DATABASE_URL=postgres://user:password@127.0.0.1:5432/warehouse_optimizer
# With no DATABASE_URL this stays exactly as before, so existing installs and
# the local dev database keep working untouched.
if os.environ.get('DATABASE_URL'):
    _DATABASE_URL = os.environ['DATABASE_URL']
    if _DATABASE_URL.startswith('postgres://'):
        # Django <4.0 style scheme; psycopg3 also accepts it but be explicit.
        _DATABASE_URL = _DATABASE_URL.replace('postgres://', 'postgresql://', 1)
    DATABASES = {
        'default': {
            # Fully replaced below by django-environ from DATABASE_URL.
            'ENGINE': 'django.db.backends.postgresql',
        }
    }
    # django-environ parses the URL into the full OPTIONS dict; falls back to a
    # plain split if the package is unavailable (it is in requirements.txt).
    try:
        import environ
        DATABASES['default'] = environ.Env.db_url_config(_DATABASE_URL)
        DATABASES['default']['CONN_HEALTH_CHECKS'] = True
        # Keep connections open between requests: the standard fix for
        # "too many connections" when several users work at once.
        DATABASES['default']['CONN_MAX_AGE'] = int(
            os.environ.get('DB_CONN_MAX_AGE', '60'))
    except Exception:
        raise RuntimeError(
            "DATABASE_URL is set but django-environ could not parse it. "
            "Install requirements (pip install -r requirements.txt)."
        )
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
            'OPTIONS': {
                'timeout': 60,
            },
            'CONN_HEALTH_CHECKS': True,
        }
    }

# Enable WAL + busy_timeout per connection so several processes (web + celery
# worker) can read while one writes, avoiding "database is locked" contention
# during long calculations. Guarded by vendor: on PostgreSQL this is a no-op.
from django.db.backends.signals import connection_created
from django.dispatch import receiver

@receiver(connection_created)
def _enable_sqlite_wal(sender, connection, **kwargs):
    if connection.vendor == 'sqlite':
        cursor = connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA busy_timeout=60000;")

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'ru'
TIME_ZONE = 'Europe/Moscow'
USE_I18N = True
USE_TZ = True

STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_DIRS = [BASE_DIR / 'static']
STATICFILES_STORAGE = 'whitenoise.storage.CompressedManifestStaticFilesStorage'

MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

# Data directory for external files (xlsx, csv, etc.)
# In Docker: set DATA_DIR=/app/Data and mount host directory
DATA_DIR = os.environ.get('DATA_DIR', BASE_DIR / 'Data')

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# Custom User Model
AUTH_USER_MODEL = 'core.User'
LOGIN_URL = '/accounts/login/'
LOGIN_REDIRECT_URL = '/'

# Celery — sync mode by default (no Redis needed for dev/single-user).
# For multi-user production set the environment variables and restart:
#   CELERY_TASK_ALWAYS_EAGER=0
#   CELERY_BROKER_URL=redis://127.0.0.1:6379/0
#   CELERY_RESULT_BACKEND=redis://127.0.0.1:6379/1
# With ALWAYS_EAGER truthy Celery runs tasks inline in the calling request, so
# a long calculation still blocks the HTTP response. Set it to a false-y value
# on the server to hand work to a real worker (see DEPLOY.md).
CELERY_TASK_ALWAYS_EAGER = os.environ.get('CELERY_TASK_ALWAYS_EAGER', '1') not in ('0', 'false', 'False', '')
CELERY_BROKER_URL = os.environ.get('CELERY_BROKER_URL', 'memory://')
CELERY_RESULT_BACKEND = os.environ.get('CELERY_RESULT_BACKEND', 'cache+memory://')
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
CELERY_TIMEZONE = TIME_ZONE
CELERY_BEAT_SCHEDULER = 'django_celery_beat.schedulers:DatabaseScheduler'


def celery_config_check(app_configs=None, **kwargs):
    """Return a list of warnings when the Celery config is self-contradictory.

    The common production mistake: Redis is installed and CELERY_BROKER_URL
    points at it, but CELERY_TASK_ALWAYS_EAGER is still truthy. Then the app
    *looks* wired to a broker yet every task runs inline in the HTTP request,
    so a multi-minute calculation blocks a gunicorn worker instead of going to
    the background worker. This is surfaced at `manage.py check` time (registered
    in apps.core.apps.CoreConfig.ready) and on every server boot.
    """
    from django.core.checks import Warning

    eager = CELERY_TASK_ALWAYS_EAGER
    broker = os.environ.get('CELERY_BROKER_URL', 'memory://')
    if eager and broker and not broker.startswith('memory://'):
        return [
            Warning(
                'Celery runs in eager mode (ALWAYS_EAGER=1) but CELERY_BROKER_URL '
                f'is set to {broker!r}. Tasks execute inline in the HTTP request '
                'instead of on a background worker — long calculations block the '
                'web server. Set CELERY_TASK_ALWAYS_EAGER=0 once Redis is up.',
                hint='Set CELERY_TASK_ALWAYS_EAGER=0 in the environment (see DEPLOY.md §9b).',
                id='celery.W001',
            )
        ]
    return []


# Django Tables
DJANGO_TABLES2_TEMPLATE = 'django_tables2/table.html'

# CORS
CORS_ALLOWED_ORIGINS = []
CORS_ALLOW_ALL_ORIGINS = DEBUG

# Logging
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '{levelname} {asctime} {module} {message}',
            'style': '{',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'verbose',
        },
    },
    'root': {
        'handlers': ['console'],
        'level': 'INFO',
    },
    'loggers': {
        'django': {
            'handlers': ['console'],
            'level': 'INFO',
            'propagate': False,
        },
        'apps': {
            'handlers': ['console'],
            'level': 'DEBUG',
            'propagate': False,
        },
    },
}
