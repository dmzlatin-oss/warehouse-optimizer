from .base import *
import os

DEBUG = False

# Read from environment variables
ALLOWED_HOSTS = [h.strip() for h in os.environ.get(
    'ALLOWED_HOSTS', 'localhost,127.0.0.1'
).split(',') if h.strip()]

# Django 4.x requires the scheme-qualified origins for POST requests (login,
# form saves) when the app runs behind a reverse proxy. Without this the site
# answers 403 "CSRF verification failed" on every form submit.
CSRF_TRUSTED_ORIGINS = [o.strip() for o in os.environ.get(
    'CSRF_TRUSTED_ORIGINS', ''
).split(',') if o.strip()]
if not CSRF_TRUSTED_ORIGINS:
    # Fall back to http://<host> for every configured host so a plain-IP
    # deployment works without extra configuration.
    CSRF_TRUSTED_ORIGINS = [f'http://{h}' for h in ALLOWED_HOSTS if h not in ('*',)]

# Security
SECURE_BROWSER_XSS_FILTER = True
SECURE_CONTENT_TYPE_NOSNIFF = True
SESSION_COOKIE_SECURE = os.environ.get('SESSION_COOKIE_SECURE', '1') == '1'
CSRF_COOKIE_SECURE = os.environ.get('CSRF_COOKIE_SECURE', '1') == '1'
X_FRAME_OPTIONS = 'DENY'

# --- HTTPS (optional, enabled by the server after TLS is configured) ---
# SECURE_SSL_REDIRECT and HSTS must ONLY be enabled after nginx really
# terminates TLS (see nginx-ssl.conf / DEPLOY.md). Enabling them on a plain
# HTTP deployment would lock users out.
SECURE_SSL_REDIRECT = os.environ.get('SECURE_SSL_REDIRECT', '0') == '1'
SECURE_HSTS_SECONDS = int(os.environ.get('SECURE_HSTS_SECONDS', '0'))
SECURE_HSTS_INCLUDE_SUBDOMAINS = SECURE_HSTS_SECONDS > 0
SECURE_HSTS_PRELOAD = SECURE_HSTS_SECONDS > 0
# nginx in front sets X-Forwarded-Proto; trust exactly one proxy hop.
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

# Data directory
DATA_DIR = os.environ.get('DATA_DIR', BASE_DIR / 'Data')

# Email
EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
EMAIL_HOST = os.environ.get('EMAIL_HOST', 'smtp.gmail.com')
EMAIL_PORT = int(os.environ.get('EMAIL_PORT', '587'))
EMAIL_USE_TLS = os.environ.get('EMAIL_USE_TLS', '1') == '1'
EMAIL_HOST_USER = os.environ.get('EMAIL_HOST_USER', '')
EMAIL_HOST_PASSWORD = os.environ.get('EMAIL_HOST_PASSWORD', '')
DEFAULT_FROM_EMAIL = os.environ.get('DEFAULT_FROM_EMAIL', 'warehouse@example.com')
