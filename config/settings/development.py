from .base import *

# Local development profile (single machine, served over plain HTTP on 0.0.0.0).
# DEBUG is OFF for security (no stack traces / settings disclosure); static and
# media are served directly by the dev server via config/urls.py so the UI still
# works without collectstatic.
DEBUG = False
ALLOWED_HOSTS = ['localhost', '127.0.0.1', '0.0.0.0', 'testserver']

# Security headers that are safe over plain HTTP (do NOT set the *Secure cookie
# flags here — they would block login over http; that belongs to production.py).
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = 'DENY'

# Do not open CORS to every origin in a hardened build.
CORS_ALLOW_ALL_ORIGINS = False
CORS_ALLOWED_ORIGINS = []

# Development-specific settings
EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'
