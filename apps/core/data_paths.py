"""Helpers for resolving data-file paths.

Data files (xlsx, csv) live OUTSIDE the application code so they can be
mounted as a volume in Docker and updated without rebuilding the image.
The directory is configured through the DATA_DIR setting:

    DATA_DIR = os.environ.get('DATA_DIR', BASE_DIR / 'Data')

Import commands accept either an absolute path, a path relative to the
current working directory, or a bare filename. In the last two cases the
file is looked up inside DATA_DIR, so the same command works on Windows
(`Data/Sales/Balt.xlsx`) and inside a container (`/app/Data/...`).
"""
import os

from django.conf import settings


def resolve_data_path(file_path):
    """Return an existing absolute path for a data file, or None.

    Resolution order:
      1. the path as given, when it already exists (absolute or CWD-relative);
      2. the same path inside DATA_DIR;
      3. the bare filename inside DATA_DIR.
    """
    if not file_path:
        return None

    expanded = os.path.expanduser(str(file_path))
    if os.path.isabs(expanded) and os.path.exists(expanded):
        return expanded
    if os.path.exists(expanded):
        return os.path.abspath(expanded)

    data_dir = str(getattr(settings, 'DATA_DIR', '') or '')
    if not data_dir:
        return None

    candidate = os.path.join(data_dir, expanded.lstrip('/\\'))
    if os.path.exists(candidate):
        return os.path.abspath(candidate)

    candidate = os.path.join(data_dir, os.path.basename(expanded))
    if os.path.exists(candidate):
        return os.path.abspath(candidate)

    # Look through subdirectories of DATA_DIR (e.g. Sales/, Stock/) so a bare
    # filename resolves regardless of which export folder it sits in.
    basename = os.path.basename(expanded)
    for root, _dirs, files in os.walk(data_dir):
        if basename in files:
            return os.path.abspath(os.path.join(root, basename))

    return None
