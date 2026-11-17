FROM python:3.12-slim

# Set environment variables
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DJANGO_SETTINGS_MODULE=config.settings.production

WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y \
    gcc \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies
COPY requirements/ /app/requirements/
RUN pip install --no-cache-dir -r /app/requirements/base.txt

# Copy project
COPY . /app/

# Create directories for media and data
RUN mkdir -p /app/media /app/Data

# Collect static files.
# Do NOT append `|| true` here: if this step fails, the image must fail to
# build. With DEBUG=False and ManifestStaticFilesStorage a missing/broken
# manifest makes the admin return 500 or unstyled pages at runtime — a failure
# that only surfaces after deployment, when a user opens /admin/.
RUN python manage.py collectstatic --noinput

EXPOSE 8000

CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "4", "--timeout", "900"]
