"""Приведение Excel-архивов к виду, ожидаемому openpyxl.

Некоторые выгрузки содержат xl/SharedStrings.xml с заглавной буквы, тогда как
openpyxl ищет xl/sharedStrings.xml. В ZIP имена чувствительны к регистру, поэтому
такие файлы не открываются стандартным способом.

Команда перепаковывает архив с нормализованными именами. Исходный файл не
изменяется; результат сохраняется рядом как *.openpyxl.xlsx.
"""
import os
import shutil
import zipfile

from django.core.management.base import BaseCommand, CommandError


RENAMES = {
    'xl/SharedStrings.xml': 'xl/sharedStrings.xml',
}


def normalize_archive(source, destination):
    """Перепаковать архив: SharedStrings.xml и ссылки на него — со строчной буквы."""
    with zipfile.ZipFile(source, 'r') as src:
        entries = [(item, src.read(item.filename)) for item in src.infolist()]

    with zipfile.ZipFile(destination, 'w', zipfile.ZIP_DEFLATED) as target:
        for info, data in entries:
            name = RENAMES.get(info.filename, info.filename)
            if name != info.filename:
                info = zipfile.ZipInfo(name, date_time=info.date_time)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = info.external_attr
            if name.endswith('.xml') or name.endswith('.rels'):
                text = data.decode('utf-8')
                text = text.replace('SharedStrings.xml', 'sharedStrings.xml')
                data = text.encode('utf-8')
            target.writestr(info, data)
    return destination


class Command(BaseCommand):
    help = 'Normalize xlsx archives so openpyxl can read them (case-insensitive SharedStrings.xml)'

    def add_arguments(self, parser):
        parser.add_argument('file_path', type=str)
        parser.add_argument('--in-place', action='store_true', help='Replace source file')

    def handle(self, *args, **options):
        from apps.core.data_paths import resolve_data_path

        path = resolve_data_path(options['file_path'])
        if not path or not os.path.isfile(path):
            raise CommandError(f'File not found: {options["file_path"]}')

        if options['in_place']:
            temporary = path + '.normalized'
            normalize_archive(path, temporary)
            shutil.move(temporary, path)
            self.stdout.write(self.style.SUCCESS(f'Normalized {os.path.basename(path)} in place'))
            return

        destination = path[:-5] + '.openpyxl.xlsx' if path.lower().endswith('.xlsx') else path + '.openpyxl.xlsx'
        normalize_archive(path, destination)
        self.stdout.write(self.style.SUCCESS(f'Created {os.path.basename(destination)}'))
