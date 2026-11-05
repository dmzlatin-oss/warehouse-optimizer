from django.shortcuts import render, redirect
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from .models import SystemSetting, ProductionCalendar


def _get_setting(key, default=''):
    try:
        return SystemSetting.objects.get(key=key, scope='global').value
    except SystemSetting.DoesNotExist:
        return default


def _set_setting(key, value, description=''):
    SystemSetting.objects.update_or_create(
        key=key, scope='global',
        defaults={'value': value, 'description': description}
    )


def safe_int(val, default=0, lo=None, hi=None):
    """Parse an int from request input without raising (prevents 500/DoS)."""
    try:
        v = int(val)
    except (ValueError, TypeError):
        return default
    if lo is not None:
        v = max(lo, v)
    if hi is not None:
        v = min(hi, v)
    return v


def safe_float(val, default=0.0, lo=None, hi=None):
    try:
        v = float(val)
    except (ValueError, TypeError):
        return default
    if lo is not None:
        v = max(lo, v)
    if hi is not None:
        v = min(hi, v)
    return v


from functools import wraps
from django.conf import settings as django_settings
from django.http import HttpResponseForbidden


def staff_required(view_func):
    """Gate a view to staff/superusers.

    Anonymous users are redirected to login (so the browser settings pages
    still behave like @login_required). Authenticated non-staff users get a
    403 — these endpoints mutate global config or trigger full re-imports and
    must not be reachable by ordinary warehouse users.
    """
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            from django.contrib.auth.views import redirect_to_login
            return redirect_to_login(request.get_full_path())
        if not (request.user.is_superuser or request.user.is_staff):
            return HttpResponseForbidden('Forbidden: staff access required')
        return view_func(request, *args, **kwargs)
    return _wrapped


@login_required
@staff_required
def settings_list(request):
    from apps.sales.models import SalesHistory

    # Get all available channels
    all_channels = sorted(SalesHistory.objects.exclude(channel='').values_list('channel', flat=True).distinct())

    if request.method == 'POST':
        # Matrix calculation parameters
        _set_setting('service_level', safe_int(request.POST.get('service_level', 95), 95, lo=0, hi=100),
                     'Уровень сервиса по умолчанию (%)')
        _set_setting('safety_stock_percentile', safe_float(request.POST.get('safety_stock_percentile', 0), 0, lo=0, hi=100),
                     'Процентиль объёма заказа для страхового запаса (%)')
        _set_setting('new_product_months', safe_int(request.POST.get('new_product_months', 12), 12, lo=0, hi=1200),
                     'Количество месяцев для определения новинки')
        _set_setting('abc_threshold_a', safe_int(request.POST.get('abc_threshold_a', 80), 80, lo=0, hi=100),
                     'ABC: порог группы А (%)')
        _set_setting('abc_threshold_b', safe_int(request.POST.get('abc_threshold_b', 95), 95, lo=0, hi=100),
                     'ABC: порог группы Б (%)')

        # Threshold values
        _set_setting('min_days_in_stock', safe_int(request.POST.get('min_days_in_stock', 30), 30, lo=0, hi=100000),
                     'Минимальное количество дней на складе')
        _set_setting('min_days_with_sales', safe_int(request.POST.get('min_days_with_sales', 10), 10, lo=0, hi=100000),
                     'Минимальное количество дней с продажами')
        _set_setting('smoothing_percentile', safe_float(request.POST.get('smoothing_percentile', 95), 95, lo=0, hi=100),
                     'Перцентиль сглаживания выбросов дневных продаж (не нулевые дни)')
        _set_setting('rounding_threshold', safe_float(request.POST.get('rounding_threshold', 0.5), 0.5, lo=0),
                     'Порог округления до паллеты (0.3/0.5/0.8)')

        # Sales channels
        selected_channels = request.POST.getlist('default_channels')
        if not selected_channels:
            selected_channels = list(all_channels)
        _set_setting('default_channels', selected_channels, 'Каналы сбыта по умолчанию для оптимизации и нормативов')

        # Data paths
        _set_setting('stock_data_path', request.POST.get('stock_data_path', ''),
                     'Путь к папке с файлами остатков')
        _set_setting('sales_data_path', request.POST.get('sales_data_path', ''),
                     'Путь к папке с файлами продаж')

        # Notification email (admin can set it here)
        _set_setting('notification_email', request.POST.get('notification_email', '').strip(),
                     'Email для автоматической рассылки отчётов')

        messages.success(request, 'Настройки сохранены')
        return redirect('core:settings_list')

    default_channels = _get_setting('default_channels', list(all_channels))

    # --- Data sources: folder paths + auto-import status -----------------
    # The schedule is read from django-celery-beat, so the page reports what is
    # actually configured and when it last ran (nothing is hard-coded here).
    from apps.nomenclature.management.commands.import_new_nomenclature import resolve_data_dir

    nomenclature_dir = resolve_data_dir() or ''

    def _schedule_info(task_name):
        """Return (enabled, 'HH:MM', last_run_or_None) for a periodic task."""
        try:
            from django_celery_beat.models import PeriodicTask
            pt = PeriodicTask.objects.filter(name=task_name).first()
        except Exception:
            return False, None, None
        if not pt:
            return False, None, None
        enabled = bool(pt.enabled)
        time_str = None
        if pt.crontab_id:
            try:
                c = pt.crontab
                time_str = f'{int(c.hour):02d}:{int(c.minute):02d}'
            except Exception:
                time_str = None
        if pt.interval_id:
            try:
                iv = pt.interval
                time_str = f'каждые {iv.every} {iv.period}'
            except Exception:
                time_str = None
        last_run = pt.last_run_at
        return enabled, time_str, last_run

    sales_enabled, sales_time, sales_last = _schedule_info('core.import_new_sales')
    stock_enabled, stock_time, stock_last = _schedule_info('core.import_new_stock')
    nom_enabled, nom_time, nom_last = _schedule_info('core.import_new_nomenclature')
    wh_enabled, wh_time, wh_last = _schedule_info('core.import_new_warehouses')

    context = {
        'service_level': _get_setting('service_level', 95),
        'safety_stock_percentile': str(_get_setting('safety_stock_percentile', 0)),
        'new_product_months': _get_setting('new_product_months', 12),
        'abc_threshold_a': _get_setting('abc_threshold_a', 80),
        'abc_threshold_b': _get_setting('abc_threshold_b', 95),
        'min_days_in_stock': _get_setting('min_days_in_stock', 30),
        'min_days_with_sales': _get_setting('min_days_with_sales', 10),
        'smoothing_percentile': str(_get_setting('smoothing_percentile', 95)),
        'rounding_threshold': str(_get_setting('rounding_threshold', 0.5)),
        'all_channels': all_channels,
        'default_channels': default_channels,
        'stock_data_path': _get_setting('stock_data_path', ''),
        'sales_data_path': _get_setting('sales_data_path', ''),
        'nomenclature_dir': nomenclature_dir,
        'notification_email': _get_setting('notification_email', ''),
        'sales_schedule': {'enabled': sales_enabled, 'time': sales_time, 'last_run': sales_last},
        'stock_schedule': {'enabled': stock_enabled, 'time': stock_time, 'last_run': stock_last},
        'nomenclature_schedule': {'enabled': nom_enabled, 'time': nom_time, 'last_run': nom_last},
        'warehouses_schedule': {'enabled': wh_enabled, 'time': wh_time, 'last_run': wh_last},
    }
    return render(request, 'settings/system_settings.html', context)


@login_required
@staff_required
def lead_time_settings(request):
    from apps.warehouses.models import Warehouse
    from apps.nomenclature.models import SKU

    if request.method == 'POST':
        # Save all cells from the matrix
        divisions = request.POST.getlist('divisions')
        places = request.POST.getlist('places')
        for div in divisions:
            for place in places:
                key = f'lead_time_{div}_{place}'
                val = request.POST.get(f'lt_{div}_{place}', '').strip()
                if val:
                    _set_setting(key, safe_int(val, 21, lo=0, hi=100000), f'Lead Time для {div} / {place}')
        messages.success(request, 'Lead Time сохранён')
        return redirect('core:lead_time_settings')

    divisions = list(Warehouse.objects.filter(is_active=True).values_list(
        'division', flat=True).distinct().order_by('division'))
    places = list(SKU.objects.filter(is_active=True).exclude(
        shipping_place='').values_list('shipping_place', flat=True).distinct().order_by('shipping_place'))

    # Build matrix
    matrix = []
    for div in divisions:
        row = {'division': div, 'cells': []}
        for place in places:
            val = _get_setting(f'lead_time_{div}_{place}', '')
            if not val:
                val = _get_setting(f'lead_time_{div}', 21)
            row['cells'].append({'place': place, 'value': val})
        matrix.append(row)

    return render(request, 'settings/lead_time_settings.html', {
        'divisions': divisions,
        'places': places,
        'matrix': matrix,
    })


@login_required
@staff_required
def coverage_period_settings(request):
    from apps.warehouses.models import Warehouse

    if request.method == 'POST':
        division = request.POST.get('division')
        for abc_class in ['A', 'B', 'C', 'New']:
            period = safe_int(request.POST.get(f'coverage_period_{abc_class}', 45), 45, lo=0, hi=100000)
            _set_setting(f'coverage_{division}_{abc_class}', period,
                         f'Период покрытия для {division} / ABC {abc_class}')
        messages.success(request, f'Период покрытия для "{division}" сохранен')
        return redirect('core:coverage_period_settings')

    divisions = Warehouse.objects.filter(is_active=True).values_list(
        'division', flat=True).distinct().order_by('division')

    items = []
    for div in divisions:
        items.append({
            'division': div,
            'A': _get_setting(f'coverage_{div}_A', 45),
            'B': _get_setting(f'coverage_{div}_B', 45),
            'C': _get_setting(f'coverage_{div}_C', 45),
            'New': _get_setting(f'coverage_{div}_New', 45),
        })

    return render(request, 'settings/coverage_period_settings.html', {
        'items': items,
    })


@login_required
@staff_required
def production_calendar(request, division=None):
    from apps.warehouses.models import Warehouse
    from datetime import date, timedelta

    divisions = Warehouse.objects.filter(is_active=True).values_list(
        'division', flat=True).distinct().order_by('division')

    if not division:
        division = divisions.first() if divisions else ''

    # Russian holidays template
    RUSSIAN_HOLIDAYS = [
        (1, 1, 'Новый год'),
        (2, 1, 'Новый год'),
        (3, 1, 'Новый год'),
        (4, 1, 'Новый год'),
        (5, 1, 'Новый год'),
        (6, 1, 'Новый год'),
        (7, 1, 'Рождество Христово'),
        (8, 1, 'Новый год'),
        (23, 2, 'День защитника Отечества'),
        (8, 3, 'Международный женский день'),
        (1, 5, 'Праздник Весны и Труда'),
        (9, 5, 'День Победы'),
        (12, 6, 'День России'),
        (4, 11, 'День народного единства'),
    ]

    # Handle POST actions
    if request.method == 'POST':
        action = request.POST.get('action')

        if action == 'save_entry':
            # Save single calendar entry
            entry_date = request.POST.get('date')
            is_work_day = request.POST.get('is_work_day') == 'on'
            comment = request.POST.get('comment', '')
            ProductionCalendar.objects.update_or_create(
                division=division, date=entry_date,
                defaults={'is_work_day': is_work_day, 'comment': comment}
            )
            messages.success(request, f'Запись за {entry_date} сохранена')

        elif action == 'generate':
            # Generate calendar for a year
            year = safe_int(request.POST.get('year', date.today().year), date.today().year, lo=1900, hi=2200)
            entries = []
            current = date(year, 1, 1)
            end = date(year, 12, 31)

            while current <= end:
                # Check if it's a holiday
                holiday_comment = ''
                for day, month, name in RUSSIAN_HOLIDAYS:
                    if current.day == day and current.month == month:
                        holiday_comment = name
                        break

                # Default: weekdays are work days, weekends are not
                is_work = current.weekday() < 5 and not holiday_comment

                entries.append(ProductionCalendar(
                    division=division,
                    date=current,
                    is_work_day=is_work,
                    comment=holiday_comment or ('Суббота' if current.weekday() == 5 else 'Воскресенье' if current.weekday() == 6 else '')
                ))
                current += timedelta(days=1)

            # Bulk create, skip duplicates
            created = 0
            for entry in entries:
                obj, was_created = ProductionCalendar.objects.update_or_create(
                    division=entry.division, date=entry.date,
                    defaults={'is_work_day': entry.is_work_day, 'comment': entry.comment}
                )
                if was_created:
                    created += 1

            messages.success(request, f'Сгенерировано {created} записей на {year} год')

        elif action == 'delete_year':
            year = safe_int(request.POST.get('year', date.today().year), date.today().year, lo=1900, hi=2200)
            deleted, _ = ProductionCalendar.objects.filter(
                division=division,
                date__year=year
            ).delete()
            messages.success(request, f'Удалено {deleted} записей за {year} год')

        return redirect('core:production_calendar_division', division=division)

    # GET: show calendar
    year = int(request.GET.get('year', date.today().year))
    calendar_entries = ProductionCalendar.objects.filter(
        division=division, date__year=year
    ).order_by('date')

    # Build month-grouped structure
    months = []
    for month_num in range(1, 13):
        month_entries = [e for e in calendar_entries if e.date.month == month_num]
        months.append({'num': month_num, 'entries': month_entries})

    return render(request, 'settings/production_calendar.html', {
        'divisions': divisions,
        'current_division': division,
        'months': months,
        'year': year,
        'today': date.today(),
    })


@login_required
@staff_required
def threshold_settings(request):
    if request.method == 'POST':
        cv_threshold = safe_float(request.POST.get('cv_threshold', 0.5), 0.5, lo=0)
        adi_threshold = safe_float(request.POST.get('adi_threshold', 21), 21, lo=0)
        smoothing_percentile = safe_float(request.POST.get('smoothing_percentile', 95), 95, lo=0, hi=100)
        _set_setting('cv_threshold', cv_threshold, 'Порог CV для классификации спроса')
        _set_setting('adi_threshold', adi_threshold, 'Порог ADI для классификации спроса (рабочие дни)')
        _set_setting('smoothing_percentile', smoothing_percentile, 'Перцентиль сглаживания выбросов дневных продаж (не нулевые дни)')
        messages.success(request, 'Пороги классификации сохранены')
        return redirect('core:threshold_settings')

    context = {
        # Render as plain strings with a dot (not localized) so <input type="number">
        # receives a valid value; Django localizes raw floats (0.7 -> 0,7) which
        # browsers reject, leaving the field blank.
        'cv_threshold': str(_get_setting('cv_threshold', 0.5)),
        'adi_threshold': str(_get_setting('adi_threshold', 21)),
        'smoothing_percentile': str(_get_setting('smoothing_percentile', 95)),
    }
    return render(request, 'settings/threshold_settings.html', context)


@login_required
@staff_required
def forecast_models_settings(request):
    ALL_MODELS = [
        ('simple_average', 'Simple Average', 'Среднее всех продаж за период. Подходит для стабильного спроса без тренда и сезонности. Самая простая модель.'),
        ('moving_average', 'Moving Average', 'Среднее последних N месяцев. Быстро реагирует на изменения, сглаживает случайные колебания.'),
        ('ses', 'SES (Эксп. сглаживание)', 'Простое экспоненциальное сглаживание. Последним данным придаётся больший вес. Для стабильного спроса без тренда.'),
        ('holt', 'Holt Linear', 'Учитывает тренд (рост или снижение). Для товаров с динамикой продаж. Использует дamped trend для устойчивости.'),
        ('holt_winters', 'Holt-Winters', 'По факту — Holt Linear с принудительно применённой групповой сезонностью (галка сезонности всегда активна). Сезонная форма берётся от номенклатурной группы артикула.'),
        ('croston', 'Croston', 'Для прерывистого (нерегулярного) спроса. Разделяет прогнозирование объёма и интервалов между продажами.'),
        ('sba', 'SBA', 'Улучшенный Croston с корректирующим коэффициентом. Рекомендован для большинства товаров с редкими продажами.'),
        ('tsb', 'TSB', 'Для очень редких продаж. Отдельно прогнозирует вероятность продажи и объём.'),
    ]

    # Models whose "apply group seasonality" checkbox is locked on (cannot be turned off)
    SEASONAL_ALWAYS = {'holt_winters'}
    DEFAULT_SEASONAL = ['holt_winters']

    if request.method == 'POST':
        selected = request.POST.getlist('models')
        if not selected:
            selected = [m[0] for m in ALL_MODELS]
        _set_setting('forecast_models', selected, 'Список активных моделей прогнозирования')
        # Seasonal opt-in: user-checked boxes + models that are always seasonal
        seasonal_sel = set(request.POST.getlist('seasonal_models')) | SEASONAL_ALWAYS
        _set_setting('forecast_models_seasonal', ','.join(sorted(seasonal_sel)),
                     'Модели, к которым применяется групповая сезонность')
        messages.success(request, 'Модели прогнозирования сохранены')
        return redirect('core:forecast_models_settings')

    # Read current selection
    current = _get_setting('forecast_models', [m[0] for m in ALL_MODELS])
    current_seasonal = _get_setting('forecast_models_seasonal', DEFAULT_SEASONAL)
    if isinstance(current_seasonal, str):
        current_seasonal = [s.strip() for s in current_seasonal.split(',') if s.strip()]

    return render(request, 'settings/forecast_models_settings.html', {
        'all_models': ALL_MODELS,
        'current_models': current,
        'current_seasonal': current_seasonal,
        'seasonal_always': SEASONAL_ALWAYS,
    })


@login_required
@staff_required
def stock_refresh(request):
    """Manual stock import from configured folder (all .xlsx), then forward-fill gaps."""
    import os
    import glob as glob_mod
    import shutil

    if request.method != 'POST':
        return redirect('core:settings_list')

    stock_path = _get_setting('stock_data_path', '')
    if not stock_path or not os.path.isdir(stock_path):
        messages.error(request, 'Путь к данным остатков не указан или не существует')
        return redirect('core:settings_list')

    # ALL excel files in the folder (no name-mask filtering)
    files = sorted(glob_mod.glob(os.path.join(stock_path, '*.xlsx')))
    # never re-process the processed/ subfolder
    files = [f for f in files if os.path.dirname(f) == os.path.normpath(stock_path)]

    if not files:
        messages.error(request, f'Файлы остатков (*.xlsx) не найдены в {stock_path}')
        return redirect('core:settings_list')

    processed_dir = os.path.join(stock_path, 'processed')
    os.makedirs(processed_dir, exist_ok=True)

    from django.core.management import call_command
    imported = 0
    for f in files:
        try:
            call_command('import_stock', f)
            imported += 1
            # move processed file aside so it is not re-imported next time
            shutil.move(f, os.path.join(processed_dir, os.path.basename(f)))
        except Exception as e:
            messages.warning(request, f'Ошибка импорта {os.path.basename(f)}: {e}')

    # Forward-fill gaps across the whole loaded history is intentionally
    # DISABLED: stock import now stores only days with changes (sparse), and
    # gap filling is done on-the-fly in task_stock_chart_api (aggregate to
    # division, then forward-fill with last-known value). Keeping the DB
    # minimal and avoiding an extra post-import calculation step.
    # try:
    #     call_command('fill_stock_gaps')
    # except Exception as e:
    #     messages.warning(request, f'Ошибка заполнения пропусков остатков: {e}')

    messages.success(request, f'Импортировано {imported} из {len(files)} файлов остатков')
    return redirect('core:settings_list')


@login_required
@staff_required
def stock_refresh_auto(request):
    """Manual trigger for automatic stock import (same as Celery task)."""
    if request.method != 'POST':
        return redirect('core:settings_list')
    from django.core.management import call_command
    try:
        call_command('import_new_stock')
        messages.success(request, 'Автоматическая загрузка остатков завершена')
    except Exception as e:
        messages.error(request, f'Ошибка загрузки остатков: {e}')
    return redirect('core:settings_list')


@login_required
@staff_required
def sales_refresh_auto(request):
    """Manual trigger for automatic sales import (same as Celery task)."""
    if request.method != 'POST':
        return redirect('core:settings_list')
    from django.core.management import call_command
    try:
        call_command('import_new_sales')
        messages.success(request, 'Автоматическая загрузка продаж завершена')
    except Exception as e:
        messages.error(request, f'Ошибка загрузки продаж: {e}')
    return redirect('core:settings_list')


@login_required
@staff_required
def nomenclature_refresh_auto(request):
    """Manual trigger for the nomenclature (ENS) import (same as Celery task)."""
    if request.method != 'POST':
        return redirect('core:settings_list')
    from django.core.management import call_command
    try:
        call_command('import_new_nomenclature')
        messages.success(request, 'Загрузка справочника номенклатуры (ENS) завершена')
    except Exception as e:
        messages.error(request, f'Ошибка загрузки номенклатуры: {e}')
    return redirect('core:settings_list')


@login_required
@staff_required
def warehouses_refresh_auto(request):
    """Manual trigger for the warehouse import (same as Celery task)."""
    if request.method != 'POST':
        return redirect('core:settings_list')
    from django.core.management import call_command
    try:
        call_command('import_new_warehouses')
        messages.success(request, 'Загрузка справочника складов завершена')
    except Exception as e:
        messages.error(request, f'Ошибка загрузки складов: {e}')
    return redirect('core:settings_list')


@login_required
@staff_required
def nomenclature_refresh(request):
    """Full reload of nomenclature from the ENS file in DATA_DIR (all fields)."""
    if request.method != 'POST':
        return redirect('core:settings_list')
    from django.core.management import call_command
    import os, glob
    from django.conf import settings
    data_dir = os.environ.get('DATA_DIR') or getattr(settings, 'DATA_DIR', '')
    candidates = sorted(glob.glob(os.path.join(data_dir, 'ENS*.xlsx'))) if data_dir and os.path.isdir(data_dir) else []
    candidates = [f for f in candidates if not os.path.basename(f).startswith('~$')]
    candidates = [f for f in candidates if os.path.basename(f).lower() != 'ens.openpyxl.xlsx']
    if not candidates:
        messages.error(request, 'Файл ENS*.xlsx не найден в папке данных')
        return redirect('core:settings_list')
    f = max(candidates, key=os.path.getmtime)
    try:
        call_command('import_nomenclature', f)
        messages.success(request, f'Полная загрузка номенклатуры из {os.path.basename(f)} завершена')
    except Exception as e:
        messages.error(request, f'Ошибка загрузки номенклатуры: {e}')
    return redirect('core:settings_list')


@login_required
@staff_required
def warehouses_refresh(request):
    """Full reload of warehouses from the Warehauses file in DATA_DIR (all fields)."""
    if request.method != 'POST':
        return redirect('core:settings_list')
    from django.core.management import call_command
    import os, glob
    from django.conf import settings
    data_dir = os.environ.get('DATA_DIR') or getattr(settings, 'DATA_DIR', '')
    candidates = sorted(glob.glob(os.path.join(data_dir, 'Warehauses*.xlsx'))) if data_dir and os.path.isdir(data_dir) else []
    candidates = [f for f in candidates if not os.path.basename(f).startswith('~$')]
    candidates = [f for f in candidates if os.path.basename(f).lower() != 'warehauses.openpyxl.xlsx']
    if not candidates:
        messages.error(request, 'Файл Warehauses*.xlsx не найден в папке данных')
        return redirect('core:settings_list')
    f = max(candidates, key=os.path.getmtime)
    try:
        call_command('import_warehouses', f)
        messages.success(request, f'Полная загрузка складов из {os.path.basename(f)} завершена')
    except Exception as e:
        messages.error(request, f'Ошибка загрузки складов: {e}')
    return redirect('core:settings_list')


@login_required
@staff_required
def sales_refresh(request):
    """Manual sales import from configured folder (all .xlsx). No gap-filling."""
    import os
    import glob as glob_mod
    import shutil

    if request.method != 'POST':
        return redirect('core:settings_list')

    sales_path = _get_setting('sales_data_path', '')
    if not sales_path or not os.path.isdir(sales_path):
        messages.error(request, 'Путь к данным продаж не указан или не существует')
        return redirect('core:settings_list')

    # ALL excel files in the folder (no name-mask filtering)
    files = sorted(glob_mod.glob(os.path.join(sales_path, '*.xlsx')))
    files = [f for f in files if os.path.dirname(f) == os.path.normpath(sales_path)]

    if not files:
        messages.error(request, f'Файлы продаж (*.xlsx) не найдены в {sales_path}')
        return redirect('core:settings_list')

    processed_dir = os.path.join(sales_path, 'processed')
    os.makedirs(processed_dir, exist_ok=True)

    from django.core.management import call_command
    imported = 0
    for f in files:
        try:
            call_command('import_sales', f)
            imported += 1
            shutil.move(f, os.path.join(processed_dir, os.path.basename(f)))
        except Exception as e:
            messages.warning(request, f'Ошибка импорта {os.path.basename(f)}: {e}')

    messages.success(request, f'Импортировано {imported} из {len(files)} файлов продаж')
    return redirect('core:settings_list')


@login_required
@staff_required
def notification_settings(request):
    from apps.notifications.models import NotificationTemplate
    templates = NotificationTemplate.objects.all()
    return render(request, 'settings/notification_settings.html', {'templates': templates})


@login_required
@staff_required
def unit_rounding_settings(request):
    """Per storage-unit rounding preferences (whole units / box multiple)."""
    from apps.nomenclature.models import UnitRoundingSetting

    if request.method == 'POST':
        checked = set(request.POST.getlist('units'))
        # Update all existing rows (keep rows even if unchecked -> old pref kept)
        for row in UnitRoundingSetting.objects.all():
            row.round = row.unit in checked
            row.save(update_fields=['round'])
        messages.success(request, 'Настройки округления по единицам хранения сохранены')
        return redirect('core:unit_rounding_settings')

    units = UnitRoundingSetting.objects.all().order_by('unit')
    return render(request, 'settings/unit_rounding_settings.html', {'units': units})
