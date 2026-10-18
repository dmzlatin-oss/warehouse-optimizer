from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.db.models import Q
from .models import AssortmentTask, AssortmentCompareUserSettings
from apps.storage_standards.models import AssortmentStandard
import json


# === Indicator catalog (maximal set from optimization + storage standards) ===
# key format: "<source>__<field>"  (source: opt = task.result, std = AssortmentStandard)
INDICATOR_GROUPS = [
    {
        'source': 'opt',
        'label': 'Оптимизация',
        'indicators': [
            {'key': 'opt__abc_div', 'field': 'abc_div', 'label': 'ABC-анализ'},
            {'key': 'opt__coverage', 'field': 'coverage', 'label': 'Покрытие'},
            {'key': 'opt__fulfilled_value', 'field': 'fulfilled_value', 'label': 'Выполненный объём'},
            {'key': 'opt__fulfilled_orders', 'field': 'fulfilled_orders', 'label': 'Выполнено заказов'},
            {'key': 'opt__sku_count', 'field': 'sku_count', 'label': 'Кол-во SKU'},
            {'key': 'opt__status', 'field': 'status', 'label': 'Статус'},
        ],
    },
    {
        'source': 'std',
        'label': 'Нормативы (расчёт запасов)',
        'indicators': [
            {'key': 'std__selected', 'field': 'selected', 'label': 'Матрица после корректировки'},
            {'key': 'std__auto_selected', 'field': 'auto_selected', 'label': 'Матрица (авто)'},
            {'key': 'std__core_significance', 'field': 'core_significance',
             'label': 'Значимость (порог входа, %)'},
            {'key': 'std__core_significance_base', 'field': 'core_significance_base',
             'label': 'Значимость: база покрытия, %'},
            {'key': 'std__demand_value', 'field': 'demand_value', 'label': 'Значение спроса'},
            {'key': 'std__demand_share', 'field': 'demand_share', 'label': 'Доля спроса %'},
            {'key': 'std__abc_div', 'field': 'abc_div', 'label': 'ABC (нормативы)'},
            {'key': 'std__is_new', 'field': 'is_new', 'label': 'Новинка'},
            {'key': 'std__demand_type', 'field': 'demand_type', 'label': 'Тип спроса'},
            {'key': 'std__adi', 'field': 'adi', 'label': 'ADI'},
            {'key': 'std__cv2', 'field': 'cv2', 'label': 'CV²'},
            {'key': 'std__forecast_model', 'field': 'forecast_model', 'label': 'Модель прогноза'},
            {'key': 'std__mape', 'field': 'mape', 'label': 'MAPE %'},
            {'key': 'std__forecast_m1', 'field': 'forecast_m1', 'label': 'Прогноз мес.1'},
            {'key': 'std__forecast_m2', 'field': 'forecast_m2', 'label': 'Прогноз мес.2'},
            {'key': 'std__forecast_m3', 'field': 'forecast_m3', 'label': 'Прогноз мес.3'},
            {'key': 'std__safety_stock', 'field': 'safety_stock', 'label': 'Страховой запас'},
            {'key': 'std__reorder_point', 'field': 'reorder_point', 'label': 'Точка заказа'},
            {'key': 'std__max_stock', 'field': 'max_stock', 'label': 'Максимальный запас'},
            {'key': 'std__avg_daily_sales', 'field': 'avg_daily_sales', 'label': 'Сред. продажи/день'},
            {'key': 'std__avg_daily_forecast', 'field': 'avg_daily_forecast', 'label': 'Сред. прогноз/день'},
            {'key': 'std__period_sales_qty', 'field': 'period_sales_qty', 'label': 'Продажи за период'},
            {'key': 'std__period_revenue', 'field': 'period_revenue', 'label': 'Выручка за период'},
            {'key': 'std__lead_time_days', 'field': 'lead_time_days', 'label': 'Lead Time (дни)'},
            {'key': 'std__coverage_period_days', 'field': 'coverage_period_days', 'label': 'Период покрытия'},
            {'key': 'std__ss_method', 'field': 'ss_method', 'label': 'Метод страх. запаса'},
            {'key': 'std__allowed_shipment_in_boxes', 'field': 'allowed_shipment_in_boxes', 'label': 'Короб. отгрузка'},
            {'key': 'std__standard_package_size', 'field': 'standard_package_size', 'label': 'Размер паллеты'},
            {'key': 'std__box_package_size', 'field': 'box_package_size', 'label': 'Размер коробки'},
            {'key': 'std__comment', 'field': 'comment', 'label': 'Комментарий'},
            {'key': 'std__user_safety_stock', 'field': 'user_safety_stock', 'label': 'Страх. запас (вручную)'},
            {'key': 'std__user_reorder_point', 'field': 'user_reorder_point', 'label': 'Точка заказа (вручную)'},
            {'key': 'std__user_max_stock', 'field': 'user_max_stock', 'label': 'Макс. запас (вручную)'},
        ],
    },
]

# Flat key -> meta
INDICATOR_MAP = {}
for _g in INDICATOR_GROUPS:
    for _i in _g['indicators']:
        INDICATOR_MAP[_i['key']] = _i

DEFAULT_INDICATORS = ['std__selected', 'std__safety_stock', 'std__max_stock']

# Nomenclature columns shown for every SKU
NOMENCLATURE_COLS = [
    {'key': 'code', 'label': 'Код'},
    {'key': 'article', 'label': 'Артикул'},
    {'key': 'name', 'label': 'Наименование'},
    {'key': 'uom', 'label': 'Ед.изм'},
    {'key': 'bl', 'label': 'Направление'},
    {'key': 'pg', 'label': 'Группа'},
    {'key': 'series', 'label': 'Серия'},
    {'key': 'size', 'label': 'Формат'},
    {'key': 'colour', 'label': 'Цвет'},
    {'key': 'surface', 'label': 'Фактура'},
    {'key': 'segment', 'label': 'Сегмент'},
    {'key': 'is_new', 'label': 'Новинка'},
    {'key': 'flagship', 'label': 'Флагман'},
    {'key': 'active_article', 'label': 'Акт.'},
]


@login_required
def compare_versions(request):
    """Page for comparing different optimization versions."""
    tasks = AssortmentTask.objects.filter(
        status='completed'
    ).order_by('-created_at')

    tasks_data = []
    for t in tasks:
        params = t.params or {}
        df = params.get('date_from') or ''
        dt = params.get('date_to') or ''

        def _fmt(d):
            if not d:
                return ''
            s = str(d)
            if len(s) >= 10 and s[4] == '-':
                try:
                    from datetime import datetime
                    return datetime.strptime(s[:10], '%Y-%m-%d').strftime('%d.%m.%Y')
                except ValueError:
                    return s
            return s

        period = ' — '.join(p for p in (_fmt(df), _fmt(dt)) if p) or '—'
        tasks_data.append({
            'id': t.id,
            'division': t.division,
            'coverage': str(t.target_coverage),
            'date': t.created_at.strftime('%d.%m.%Y %H:%M'),
            'period': period,
            'criterion': t.optimization_criterion or '',
        })

    indicators_data = [
        {'source': g['source'], 'label': g['label'],
         'indicators': [{'key': i['key'], 'label': i['label']} for i in g['indicators']]}
        for g in INDICATOR_GROUPS
    ]

    return render(request, 'assortment/compare_versions.html', {
        # Pass raw Python structures; json_script serializes them correctly.
        # (Do NOT pre-dump with json.dumps — that double-serializes and breaks
        #  JSON.parse in the browser, leaving ALL_TASKS as a string.)
        'tasks_json': tasks_data,
        'indicators_json': indicators_data,
    })


def _value_for(task, item, key):
    """Return the comparison value for (task, AssortmentStandard item, indicator key)."""
    prefix, field = key.split('__', 1)
    if prefix == 'std':
        if item is None:
            return None
        # Matrix fields moved to AssortmentResultItem (single source of truth);
        # AssortmentStandard only references them via result_item.
        if field in ('selected', 'auto_selected'):
            ri = item.result_item
            return bool(getattr(ri, field)) if ri else False
        # Significance thresholds live on the result item too, and are plain
        # integers rather than booleans - None means the sweep did not place the
        # article, which must stay null rather than reading as 0 or 95.
        if field in ('core_significance', 'core_significance_base'):
            ri = item.result_item
            return getattr(ri, field, None) if ri else None
        val = getattr(item, field, None)
        # Decimal / bool -> JSON-serialisable
        if val is None:
            return None
        if isinstance(val, bool):
            return val
        if hasattr(val, 'normalize'):  # Decimal
            return float(val)
        return val
    else:  # opt -> task.result
        result = task.result or {}
        if field == 'abc_div':
            return result.get('abc_div', {}).get(str(item.sku_id if item else None), '-') if item else '-'
        return result.get(field)


def compare_api(request):
    """API: returns comparison data for selected task IDs and chosen indicators, with server-side filters."""
    task_ids_str = request.GET.get('task_ids', '')
    indicators_str = request.GET.get('indicators', '')
    if not task_ids_str:
        return JsonResponse({'error': 'No task_ids'}, status=400)

    try:
        task_ids = [int(x) for x in task_ids_str.split(',') if x.strip()]
    except ValueError:
        return JsonResponse({'error': 'Invalid task_ids'}, status=400)

    if len(task_ids) < 2:
        return JsonResponse({'error': 'Need at least 2 tasks'}, status=400)

    options_only = request.GET.get('options_only') == '1'

    # Parse indicators (default set if not provided)
    requested = [x.strip() for x in indicators_str.split(',') if x.strip()]
    indicators = [k for k in requested if k in INDICATOR_MAP] or DEFAULT_INDICATORS

    tasks = list(AssortmentTask.objects.filter(id__in=task_ids, status='completed').order_by('created_at'))

    task_info = []
    for t in tasks:
        params = t.params or {}
        df = params.get('date_from') or ''
        dt = params.get('date_to') or ''

        def _fmt(d):
            # accept 'YYYY-MM-DD' or already-formatted strings
            if not d:
                return ''
            s = str(d)
            if len(s) >= 10 and s[4] == '-':
                try:
                    from datetime import datetime
                    return datetime.strptime(s[:10], '%Y-%m-%d').strftime('%d.%m.%Y')
                except ValueError:
                    return s
            return s

        period = ' — '.join(p for p in (_fmt(df), _fmt(dt)) if p) or '—'
        task_info.append({
            'id': t.id,
            'division': t.division,
            'coverage': float(t.target_coverage),
            'date': t.created_at.strftime('%d.%m.%Y %H:%M'),
            'period': period,
            'criterion': t.optimization_criterion or '',
        })

    # Gather AssortmentStandard items per task (also used for filter options)
    all_sku_ids = set()
    task_items = {}
    for t in tasks:
        items = AssortmentStandard.objects.filter(task=t).select_related('sku')
        mapping = {it.sku_id: it for it in items}
        task_items[t.id] = mapping
        all_sku_ids.update(mapping.keys())

    from apps.nomenclature.models import SKU
    skus = SKU.objects.filter(id__in=all_sku_ids).select_related('business_line', 'product_group')
    sku_map = {s.id: s for s in skus}

    # ---- Server-side filters (nomenclature) ----
    g = request.GET.get
    f_bl = g('f_bl', '').strip()
    f_pg = g('f_pg', '').strip()
    f_abc = g('f_abc', '').strip()
    f_new = g('f_new', '').strip()
    f_active = g('f_active', '').strip()
    f_flagship = g('f_flagship', '').strip()
    f_segment = g('f_segment', '').strip()
    f_series = g('f_series', '').strip()
    f_collection = g('f_collection', '').strip()
    f_article = g('f_article', '').strip()
    f_colour = g('f_colour', '').strip()
    f_surface = g('f_surface', '').strip()

    def bool_match(val, filt):
        if not filt:
            return True
        target = (filt == 'Да')
        return val == target

    filtered_ids = set()
    for sku_id in all_sku_ids:
        s = sku_map.get(sku_id)
        if not s:
            continue
        if f_bl and str(s.business_line) != f_bl:
            continue
        if f_pg and str(s.product_group) != f_pg:
            continue
        if f_segment and (s.price_segment or '') != f_segment:
            continue
        if f_series and (s.series or '') != f_series:
            continue
        if f_collection and (s.collection or '') != f_collection:
            continue
        if f_colour and (s.colour or '') != f_colour:
            continue
        if f_surface and (s.surface_type or '') != f_surface:
            continue
        if f_article and f_article.lower() not in (s.article or '').lower():
            continue
        # Расчётный признак новинки берём из AssortmentStandard (task_items),
        # а не из SKU: поле SKU.is_new удалено, made_to_order — отдельный признак.
        _std_is_new = any(it.is_new for t in tasks for it in task_items[t.id].values() if it.sku_id == sku_id)
        if not bool_match(_std_is_new, f_new):
            continue
        if not bool_match(s.is_active, f_active):
            continue
        if not bool_match(s.flagship_collection, f_flagship):
            continue
        if f_abc:
            # ABC from any task's AssortmentStandard.abc_div
            abc_set = set()
            for t in tasks:
                it = task_items[t.id].get(sku_id)
                if it and it.abc_div:
                    abc_set.add(it.abc_div)
            if f_abc not in abc_set:
                continue
        filtered_ids.add(sku_id)
    # Replace all_sku_ids with filtered set
    all_sku_ids = filtered_ids

    # ---- Filter options (for the UI) ----
    def uniq(fn):
        return sorted({fn(s) for s in sku_map.values() if fn(s)})
    abc_options = sorted({it.abc_div for t in tasks for it in task_items[t.id].values() if it.abc_div})
    filter_options = {
        'bl': uniq(lambda s: str(s.business_line) if s.business_line else ''),
        'pg': uniq(lambda s: str(s.product_group) if s.product_group else ''),
        'segment': uniq(lambda s: s.price_segment or ''),
        'series': uniq(lambda s: s.series or ''),
        'collection': uniq(lambda s: s.collection or ''),
        'colour': uniq(lambda s: s.colour or ''),
        'surface': uniq(lambda s: s.surface_type or ''),
        'abc': abc_options,
    }

    # Light mode: caller only needs filter_options (e.g. to populate the
    # filter picker before the full comparison is loaded).
    if options_only:
        return JsonResponse({
            'tasks': [{'id': t.id, 'division': t.division} for t in tasks],
            'filter_options': filter_options,
        })

    indicator_meta = [{'key': k, 'label': INDICATOR_MAP[k]['label']} for k in indicators]

    rows = []
    for sku_id in all_sku_ids:
        s = sku_map.get(sku_id)
        if not s:
            continue
        row = {
            'code': s.exchange_code,
            'article': s.article,
            'name': s.name,
            'uom': s.unit_of_measure,
            'bl': str(s.business_line) if s.business_line else '',
            'pg': str(s.product_group) if s.product_group else '',
            'series': s.series,
            'collection': s.collection,
            'size': s.size,
            'colour': s.colour,
            'surface': s.surface_type,
            'segment': s.price_segment,
            'is_new': any(it.is_new for t in tasks for it in task_items[t.id].values() if it.sku_id == s.id),
            'flagship': s.flagship_collection,
            'active_article': s.is_active,
            'values': {},
        }
        for t in tasks:
            tid = str(t.id)
            item = task_items.get(t.id, {}).get(sku_id)
            row['values'][tid] = {
                key: _value_for(t, item, key) for key in indicators
            }
        rows.append(row)

    rows.sort(key=lambda r: r['code'])

    return JsonResponse({
        'tasks': task_info,
        'indicators': indicator_meta,
        'rows': rows,
        'filter_options': filter_options,
    })



@login_required
def compare_settings_api(request, task_id=None):
    """GET: load per-user comparison settings (task-specific, fallback to global). POST: save."""
    user = request.user
    task = None
    if task_id:
        task = AssortmentTask.objects.filter(pk=task_id).first()

    def payload(obj):
        if not obj:
            return JsonResponse({'ok': True, 'settings': None})
        return JsonResponse({
            'ok': True,
            'settings': {
                'column_order': obj.column_order or [],
                'visible_columns': obj.visible_columns or [],
                'indicators': obj.indicators or [],
                'filter_values': obj.filter_values or {},
            },
        })

    if request.method == 'GET':
        if task:
            obj = AssortmentCompareUserSettings.objects.filter(user=user, task=task).first()
            if obj:
                return payload(obj)
        obj = AssortmentCompareUserSettings.objects.filter(user=user, task__isnull=True).first()
        return payload(obj)

    if request.method == 'POST':
        import json as _json
        try:
            data = _json.loads(request.body or '{}')
        except (ValueError, TypeError):
            return JsonResponse({'ok': False, 'error': 'bad json'}, status=400)
        obj, _ = AssortmentCompareUserSettings.objects.get_or_create(user=user, task=task)
        obj.column_order = data.get('column_order', obj.column_order)
        obj.visible_columns = data.get('visible_columns', obj.visible_columns)
        obj.indicators = data.get('indicators', obj.indicators)
        obj.filter_values = data.get('filter_values', obj.filter_values)
        obj.save()
        return JsonResponse({'ok': True, 'settings': {
            'column_order': obj.column_order,
            'visible_columns': obj.visible_columns,
            'indicators': obj.indicators,
            'filter_values': obj.filter_values,
        }})

    return JsonResponse({'ok': False, 'error': 'method not allowed'}, status=405)