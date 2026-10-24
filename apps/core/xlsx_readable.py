"""Make an xlsx readable by openpyxl WITHOUT leaving a file in the data folders.

Some exports (1C in particular) store the shared-strings table as
`xl/SharedStrings.xml` with a capital S, while openpyxl looks for
`xl/sharedStrings.xml`. Zip names are case-sensitive, so such a file cannot be
opened at all.

The archive is repacked with the corrected name. The repacked copy used to be
written NEXT TO the source (`<name>.normalized.xlsx` / `<name>.openpyxl.xlsx`),
which put throwaway copies into the live data folders. They now go to the
system temp directory, which is cleaned by the OS, and are removed right after
the workbook is closed.
"""
import os
import tempfile
import zipfile


def ensure_readable_xlsx(file_path):
    """Return a path openpyxl can read: the file itself, or a temp copy.

    The returned path is `file_path` when no fix was needed (nothing to clean
    up), otherwise a path in the system temp directory.
    """
    with zipfile.ZipFile(file_path, 'r') as z:
        names = z.namelist()

    if any(n == 'xl/sharedStrings.xml' for n in names):
        return file_path
    if not any(n == 'xl/SharedStrings.xml' for n in names):
        return file_path

    dest = _repack_to_temp(file_path)
    return dest


def _repack_to_temp(source):
    """Repack `source` with lowercase SharedStrings.xml into a temp file."""
    base = os.path.basename(source)
    fd, dest = tempfile.mkstemp(prefix='wo_', suffix='_' + base, dir=_temp_dir())
    os.close(fd)
    os.unlink(dest)  # mkstemp creates it; ZipFile wants to create it itself

    with zipfile.ZipFile(source, 'r') as src:
        entries = [(item, src.read(item.filename)) for item in src.infolist()]

    with zipfile.ZipFile(dest, 'w', zipfile.ZIP_DEFLATED) as target:
        for info, data in entries:
            name = 'xl/sharedStrings.xml' if info.filename == 'xl/SharedStrings.xml' else info.filename
            if name != info.filename:
                info = zipfile.ZipInfo(name, date_time=info.date_time)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = info.external_attr
            if name.endswith('.xml') or name.endswith('.rels'):
                text = data.decode('utf-8')
                text = text.replace('SharedStrings.xml', 'sharedStrings.xml')
                data = text.encode('utf-8')
            target.writestr(info, data)

    return dest


def _temp_dir():
    """Temp directory for repacked copies (TMPDIR/TEMP/TMP, never a data folder)."""
    for var in ('TMPDIR', 'TEMP', 'TMP'):
        value = os.environ.get(var)
        if value and os.path.isdir(value):
            return value
    return tempfile.gettempdir()


def is_temp_copy(file_path):
    """True when `file_path` is a repacked copy this module created."""
    return file_path != '' and os.path.dirname(file_path) == _temp_dir() \
        and os.path.basename(file_path).startswith('wo_')


def discard_temp_copy(file_path):
    """Remove a repacked copy. Safe to call on a file that is not one."""
    if not is_temp_copy(file_path):
        return
    try:
        os.unlink(file_path)
    except OSError:
        pass
