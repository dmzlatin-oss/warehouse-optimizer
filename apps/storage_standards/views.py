from django.shortcuts import render, get_object_or_404, redirect
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.http import JsonResponse
from django.db.models import Q
from django.db.models import OuterRef, Subquery
from django.db import transaction
from django.utils import timezone
from .models import StorageStandard, StorageStandardParams, ForecastResult, AssortmentStandard
from .models import StorageStandardUserSettings, AssortmentModelMape
from apps.core.views import safe_int, safe_float
from apps.core import access


def _owns_task(user, task):
    """Access control for a single assortment task (division-based).

    Delegates to apps.core.access so every app shares one rule: admins see
    everything, other users see tasks of the divisions granted to them, and a
    user with no grant sees nothing.
    """
    return access.can_access_task(user, task)


def _forbidden(task_id):
    return JsonResponse(
        {'error': 'Forbidden: you do not have access to this task'},
        status=403,
    )


@login_required
def task_list(request):
    standards = StorageStandard.objects.select_related('warehouse', 'sku').all()[:100]
    return render(request, 'storage_standards/task_list.html', {'standards': standards})


@login_required
def task_detail(request, pk):
    standard = get_object_or_404(StorageStandard, pk=pk)
    forecast = ForecastResult.objects.filter(
        warehouse=standard.warehouse, sku=standard.sku
    ).first()
    return render(request, 'storage_standards/task_detail.html', {
        'standard': standard, 'forecast': forecast,
    })


@login_required
def run_calculation(request):
    """Disabled.

    Storage-standard calculation now runs exclusively from the assortment
    document (standards_calculate -> _calculate_all_standards), which honours
    the chosen period and applies group seasonality. This legacy warehouse-wide
    path is intentionally turned off to keep a single source of truth.
    """
    messages.warning(request, 'Расчёт по складу отключён — используйте расчёт из документа ассортимента.')
    return redirect('storage_standards:task_list')


@login_required
def forecast_detail(request, sku_id):
    from apps.nomenclature.models import SKU
    sku = get_object_or_404(SKU, pk=sku_id)
    forecasts = ForecastResult.objects.filter(sku=sku).select_related('warehouse')
    return render(request, 'storage_standards/forecast_detail.html', {
        'sku': sku, 'forecasts': forecasts,
    })


@login_required
def standards_from_assortment(request, task_id):
    """Page for calculating storage standards based on assortment optimization results."""
    from apps.assortment.models import AssortmentTask
    task = get_object_or_404(AssortmentTask, pk=task_id)
    if not _owns_task(request.user, task):
        return _forbidden(task_id)
    if task.status != 'completed':
        messages.error(request, 'Задача оптимизации еще не завершена')
        return redirect('assortment:task_detail', pk=task_id)
    return render(request, 'storage_standards/standards_calculation.html', {'task': task})


@login_required
def standards_calculate(request, task_id):
    """Run calculation and return JSON."""
    from apps.assortment.models import AssortmentTask
    from django.http import JsonResponse

    task = get_object_or_404(AssortmentTask, pk=task_id)
    if not _owns_task(request.user, task):
        return _forbidden(task_id)

    if request.method == 'POST':
        # Long job (~minutes). When a real Celery worker is available, hand the
        # work to it and answer immediately so the HTTP connection is not held
        # for the whole calculation. In eager mode (dev / no broker) the very
        # same pipeline runs inline, which keeps single-user behaviour intact.
        from django.conf import settings as _settings
        if not getattr(_settings, 'CELERY_TASK_ALWAYS_EAGER', True):
            from apps.storage_standards.tasks import calculate_task_standards
            calculate_task_standards.delay(task_id)
            return JsonResponse({'ok': True, 'queued': True}, status=202)

        # Concurrency guard (compare-and-swap). A full recalculation takes
        # minutes and rewrites every row for this task, so two users hitting
        # "Calculate" at the same time would interleave DELETE + bulk_create
        # and produce a half-written table (or a unique-constraint error).
        # This single conditional UPDATE is atomic in the database: exactly one
        # caller flips the task to 'running'; anyone else gets 409 and must
        # wait instead of corrupting the result.
        from apps.assortment.models import AssortmentTask as _Task
        claimed = _Task.objects.filter(
            pk=task_id, status__in=['pending', 'failed', 'completed']
        ).update(status='running', started_at=timezone.now())
        if not claimed:
            return JsonResponse(
                {'ok': False, 'error': 'Расчёт по этой задаче уже выполняется'},
                status=409,
            )

        try:
            _calculate_all_standards(task, recalculate=True)
            count = AssortmentStandard.objects.filter(task=task).count()
        except Exception:
            _Task.objects.filter(pk=task_id).update(status='failed')
            raise
        _Task.objects.filter(pk=task_id).update(status='completed')
        return JsonResponse({'ok': True, 'count': count})

    return JsonResponse({'error': 'POST required'}, status=405)


def standards_model_mape_api(request, task_id):
    """API: model-comparison matrix (SKU x model MAPE).

    Returns ALL SKU rows (no pagination) for a single scrollable table.
    Rows can be sorted by any base column (default: period_sales_qty desc)
    or by a specific model's MAPE. Each row carries the 8 model MAPE cells
    plus extended assortment/standard fields. Color hints (best/worst per
    row) are computed client-side; we only return raw values.
    """
    from apps.assortment.models import AssortmentTask
    from apps.nomenclature.models import SKU

    task = get_object_or_404(AssortmentTask, pk=task_id)
    if not _owns_task(request.user, task):
        return _forbidden(task_id)

    sort = request.GET.get('sort', 'period_sales_qty')
    order = request.GET.get('order', 'desc')
    search = request.GET.get('search', '').strip()

    # Columns we allow sorting on (base columns on AssortmentStandard / SKU,
    # or a model name -> sort by that model's MAPE).
    allowed_base = {
        'exchange_code', 'article', 'name', 'product_group', 'business_line',
        'collection', 'series', 'collection_year', 'size', 'colour',
        'surface_type', 'price_segment', 'shipping_place', 'package_type',
        'unit_of_measure', 'is_new', 'flagship_collection', 'discontinued',
        'made_to_order', 'is_active', 'allowed_shipment_in_boxes',
        'abc_div', 'period_sales_qty', 'period_revenue', 'demand_type',
        'adi', 'cv2', 'coverage_period_days', 'safety_stock',
        'reorder_point', 'max_stock', 'demand_share', 'lead_time_days',
        'avg_daily_sales', 'avg_daily_forecast', 'forecast_m1', 'forecast_m2',
        'forecast_m3', 'user_safety_stock', 'user_reorder_point', 'user_max_stock',
        'ss_method', 'result_item__selected', 'result_item__auto_selected',
        'result_item__core_significance', 'result_item__core_significance_base',
        'result_item__local_demand_index',
    }
    order_prefix = '-' if order == 'desc' else ''

    qs = AssortmentStandard.objects.filter(task=task).select_related(
        'sku', 'sku__product_group', 'sku__business_line', 'result_item')
    if search:
        q = (Q(sku__name__icontains=search)
             | Q(sku__article__icontains=search)
             | Q(sku__collection__icontains=search)
             | Q(sku__series__icontains=search))
        try:
            code = int(search)
            q |= Q(sku__exchange_code=code)
        except ValueError:
            pass
        qs = qs.filter(q)

    f_in_matrix = request.GET.get('f_in_matrix', '')
    if f_in_matrix == 'yes': qs = qs.filter(result_item__selected=True)
    elif f_in_matrix == 'no': qs = qs.filter(result_item__selected=False)

    # Significance bands, matching the document table and its colours. 'Без значения'
    # is separate on purpose: unscored is not the same as weak.
    f_significance = request.GET.get('f_significance', '').strip()
    if f_significance == 'Ядро (≤50%)':
        qs = qs.filter(result_item__core_significance__isnull=False,
                       result_item__core_significance__lte=50)
    elif f_significance == 'Значимая (51–70%)':
        qs = qs.filter(result_item__core_significance__gt=50,
                       result_item__core_significance__lte=70)
    elif f_significance == 'Заметная (71–85%)':
        qs = qs.filter(result_item__core_significance__gt=70,
                       result_item__core_significance__lte=85)
    elif f_significance == 'Слабая (86–95%)':
        qs = qs.filter(result_item__core_significance__gt=85)
    elif f_significance == 'Без значения':
        qs = qs.filter(result_item__core_significance__isnull=True)

    # Local demand index bands, matching the document table and its colours.
    # 'Нет в подразделении' means the SKU has no sales in the division but has
    # sales in the group — a bad indicator, shown as a dash with dark-red.
    f_local_demand = request.GET.get('f_local_demand', '').strip()
    if f_local_demand == 'Нет в подразделении':
        qs = qs.filter(result_item__local_demand_index__isnull=True)
    elif f_local_demand == '≥ 1,5 (значительно лучше)':
        qs = qs.filter(result_item__local_demand_index__gte=1.5)
    elif f_local_demand == '1,2 – 1,5 (лучше)':
        qs = qs.filter(result_item__local_demand_index__gte=1.2,
                       result_item__local_demand_index__lt=1.5)
    elif f_local_demand == '0,8 – 1,2 (близко к группе)':
        qs = qs.filter(result_item__local_demand_index__gte=0.8,
                       result_item__local_demand_index__lt=1.2)
    elif f_local_demand == '0,5 – 0,8 (хуже)':
        qs = qs.filter(result_item__local_demand_index__gte=0.5,
                       result_item__local_demand_index__lt=0.8)
    elif f_local_demand == '≤ 0,5 (значительно хуже)':
        qs = qs.filter(result_item__local_demand_index__lt=0.5)

    f_in_matrix_orig = request.GET.get('f_in_matrix_orig', '')
    if f_in_matrix_orig == 'yes': qs = qs.filter(result_item__auto_selected=True)
    elif f_in_matrix_orig == 'no': qs = qs.filter(result_item__auto_selected=False)

    # Exclusion reason filter (articles NOT in the matrix, grouped by why).
    from apps.assortment.cleaning import (
        REASON_INACTIVE, REASON_MIN, REASON_IQR, REASON_NEW, REASON_NOT_SELECTED,
    )
    f_exclusion = request.GET.get('f_exclusion', '').strip()
    if f_exclusion:
        reason_map = {
            'В матрице': '',
            'inactive': REASON_INACTIVE,
            'min_cut': REASON_MIN,
            'new_cut': REASON_NEW,
            'iqr_cut': REASON_IQR,
            'not_selected': REASON_NOT_SELECTED,
        }
        reason = reason_map.get(f_exclusion)
        if reason is not None:
            qs = qs.filter(result_item__exclusion_reason=reason)

    # Apply the SAME dynamic filters as the norms API so that selections made
    # on the norms tab also narrow the models sheet (shared activeFilters state).
    for param, field in [
        ('f_bl', 'sku__business_line__name'), ('f_pg', 'sku__product_group__name'),
        ('f_segment', 'sku__price_segment'), ('f_surface', 'sku__surface_type'),
        ('f_colour', 'sku__colour'), ('f_series', 'sku__series'), ('f_size', 'sku__size'),
        ('f_article', 'sku__article'),
        ('f_uom', 'sku__unit_of_measure'),
        ('f_shipping_place', 'sku__shipping_place'),
        ('f_model', 'forecast_model'),
    ]:
        val = request.GET.get(param, '').strip()
        if val:
            qs = qs.filter(**{field: val})

    for get_min, get_max, field in [
        ('f_revenue_min', 'f_revenue_max', 'period_revenue'),
        ('f_qty_min', 'f_qty_max', 'period_sales_qty'),
    ]:
        vmin = request.GET.get(get_min, '').strip()
        vmax = request.GET.get(get_max, '').strip()
        if vmin:
            qs = qs.filter(**{f'{field}__gte': float(vmin)})
        if vmax:
            qs = qs.filter(**{f'{field}__lte': float(vmax)})

    f_new = request.GET.get('f_new', '')
    if f_new == 'yes': qs = qs.filter(is_new=True)
    elif f_new == 'no': qs = qs.filter(is_new=False)

    f_abc = request.GET.get('f_abc', '')
    if f_abc: qs = qs.filter(abc_div=f_abc)

    f_demand = request.GET.get('f_demand', '')
    if f_demand: qs = qs.filter(demand_type=f_demand)

    f_boxes = request.GET.get('f_boxes', '')
    if f_boxes == 'yes': qs = qs.filter(allowed_shipment_in_boxes=True)
    elif f_boxes == 'no': qs = qs.filter(allowed_shipment_in_boxes=False)

    f_ss = request.GET.get('f_ss_method', '')
    if f_ss in ('statistical', 'empirical', 'none'):
        qs = qs.filter(ss_method=f_ss)

    # --- Filters mirrored from the optimization (assortment) tab ---
    f_active = request.GET.get('f_active', '').strip()
    if f_active == 'yes': qs = qs.filter(sku__is_active=True)
    elif f_active == 'no': qs = qs.filter(sku__is_active=False)

    f_flagship = request.GET.get('f_flagship', '').strip()
    if f_flagship == 'yes': qs = qs.filter(sku__flagship_collection=True)
    elif f_flagship == 'no': qs = qs.filter(sku__flagship_collection=False)

    f_collection = request.GET.get('f_collection', '').strip()
    if f_collection: pin_qs = pin_qs.filter(sku__collection=f_collection)

    # Additional SKU / standard attributes (mirror of the main qs filters)
    f_is_active = request.GET.get('f_is_active', '').strip()
    if f_is_active == 'yes': pin_qs = pin_qs.filter(sku__is_active=True)
    elif f_is_active == 'no': pin_qs = pin_qs.filter(sku__is_active=False)
    f_discontinued = request.GET.get('f_discontinued', '').strip()
    if f_discontinued == 'yes': pin_qs = pin_qs.filter(sku__discontinued=True)
    elif f_discontinued == 'no': pin_qs = pin_qs.filter(sku__discontinued=False)
    f_made_to_order = request.GET.get('f_made_to_order', '').strip()
    if f_made_to_order == 'yes': pin_qs = pin_qs.filter(sku__made_to_order=True)
    elif f_made_to_order == 'no': pin_qs = pin_qs.filter(sku__made_to_order=False)
    f_collection_year = request.GET.get('f_collection_year', '').strip()
    if f_collection_year: pin_qs = pin_qs.filter(sku__collection_year=f_collection_year)
    f_package_type = request.GET.get('f_package_type', '').strip()
    if f_package_type: pin_qs = pin_qs.filter(sku__package_type=f_package_type)
    f_unit_of_measure_ax = request.GET.get('f_unit_of_measure_ax', '').strip()
    if f_unit_of_measure_ax: pin_qs = pin_qs.filter(sku__unit_of_measure_ax=f_unit_of_measure_ax)
    for get_min, get_max, field in [
        ('f_demand_value_min', 'f_demand_value_max', 'demand_value'),
        ('f_demand_share_min', 'f_demand_share_max', 'demand_share'),
        ('f_user_safety_stock_min', 'f_user_safety_stock_max', 'user_safety_stock'),
        ('f_user_reorder_point_min', 'f_user_reorder_point_max', 'user_reorder_point'),
        ('f_user_max_stock_min', 'f_user_max_stock_max', 'user_max_stock'),
        ('f_collection_year_min', 'f_collection_year_max', 'sku__collection_year'),
    ]:
        vmin = request.GET.get(get_min, '').strip()
        vmax = request.GET.get(get_max, '').strip()
        if vmin:
            pin_qs = pin_qs.filter(**{f'{field}__gte': float(vmin)})
        if vmax:
            pin_qs = pin_qs.filter(**{f'{field}__lte': float(vmax)})


    # Sorting
    if sort in allowed_base:
        sort_field = {
            'exchange_code': 'sku__exchange_code',
            'article': 'sku__article',
            'name': 'sku__name',
            'product_group': 'sku__product_group__name',
            'business_line': 'sku__business_line__name',
            'collection': 'sku__collection',
            'series': 'sku__series',
            'collection_year': 'sku__collection_year',
            'size': 'sku__size',
            'colour': 'sku__colour',
            'surface_type': 'sku__surface_type',
            'price_segment': 'sku__price_segment',
            'shipping_place': 'sku__shipping_place',
            'package_type': 'sku__package_type',
            'unit_of_measure': 'sku__unit_of_measure',
            'is_new': 'is_new',
            'flagship_collection': 'sku__flagship_collection',
            'discontinued': 'sku__discontinued',
            'made_to_order': 'sku__made_to_order',
            'is_active': 'sku__is_active',
            'allowed_shipment_in_boxes': 'sku__allowed_shipment_in_boxes',
            'abc_div': 'abc_div',
            'period_sales_qty': 'period_sales_qty',
            'period_revenue': 'period_revenue',
            'demand_type': 'demand_type',
            'adi': 'adi',
            'cv2': 'cv2',
            'coverage_period_days': 'coverage_period_days',
            'safety_stock': 'safety_stock',
            'reorder_point': 'reorder_point',
            'max_stock': 'max_stock',
            'demand_share': 'demand_share',
            'lead_time_days': 'lead_time_days',
            'avg_daily_sales': 'avg_daily_sales',
            'avg_daily_forecast': 'avg_daily_forecast',
            'forecast_m1': 'forecast_m1',
            'forecast_m2': 'forecast_m2',
            'forecast_m3': 'forecast_m3',
            'user_safety_stock': 'user_safety_stock',
            'user_reorder_point': 'user_reorder_point',
            'user_max_stock': 'user_max_stock',
            'ss_method': 'ss_method',
            'result_item__selected': 'result_item__selected',
            'result_item__auto_selected': 'result_item__auto_selected',
        }[sort]
        qs = qs.order_by(f'{order_prefix}{sort_field}')
    elif sort:
        # sort by a specific model's MAPE: rank SKUs via subquery of mape
        ranked = AssortmentModelMape.objects.filter(
            task=task, sku=OuterRef('sku'), model=sort
        ).values('mape')[:1]
        order_field = '_model_mape' if order == 'asc' else '-_model_mape'
        qs = qs.annotate(_model_mape=Subquery(ranked)).order_by(order_field)
    else:
        qs = qs.order_by('-period_sales_qty')

    # Batch-load MAPE for all SKUs (one IN query)
    sku_ids = [s.sku_id for s in qs]
    mape_qs = AssortmentModelMape.objects.filter(task=task, sku_id__in=sku_ids)
    mape_by_sku = {}
    for m in mape_qs:
        mape_by_sku.setdefault(m.sku_id, {})[m.model] = m.mape

    MODEL_ORDER = [m['model'] for m in (task.model_comparison or {}).get('models', [])] or \
        ['simple_average', 'moving_average', 'ses', 'holt', 'holt_winters', 'croston', 'sba', 'tsb']

    def b(v):
        return bool(v)

    rows = []
    for s in qs:
        sku = s.sku
        mape_map = mape_by_sku.get(sku.id, {})
        rows.append({
            'sku_id': sku.id,
            'exchange_code': sku.exchange_code,
            'article': sku.article,
            'name': sku.name,
            'product_group': sku.product_group.name if sku.product_group else '',
            'business_line': sku.business_line.name if sku.business_line else '',
            'collection': sku.collection,
            'series': sku.series,
            'collection_year': sku.collection_year,
            'size': sku.size,
            'colour': sku.colour,
            'surface_type': sku.surface_type,
            'price_segment': sku.price_segment,
            'shipping_place': sku.shipping_place,
            'package_type': sku.package_type,
            'unit_of_measure': sku.unit_of_measure,
            'is_new': b(s.is_new),  # AssortmentStandard.is_new (расчётный)
            'flagship_collection': b(sku.flagship_collection),
            'discontinued': b(sku.discontinued),
            'made_to_order': b(sku.made_to_order),
            'is_active': b(sku.is_active),
            'allowed_shipment_in_boxes': b(sku.allowed_shipment_in_boxes),
            'abc_div': s.abc_div,
            'period_sales_qty': float(s.period_sales_qty or 0),
            'period_revenue': float(s.period_revenue or 0),
            'demand_type': s.demand_type,
            'adi': float(s.adi or 0),
            'cv2': float(s.cv2 or 0),
            'coverage_period_days': s.coverage_period_days,
            'safety_stock': float(s.safety_stock or 0),
            'reorder_point': float(s.reorder_point or 0),
            'max_stock': float(s.max_stock or 0),
            'demand_share': float(s.demand_share or 0),
            'lead_time_days': s.lead_time_days,
            'avg_daily_sales': float(s.avg_daily_sales or 0),
            'avg_daily_forecast': float(s.avg_daily_forecast or 0),
            'forecast_m1': float(s.forecast_m1 or 0),
            'forecast_m2': float(s.forecast_m2 or 0),
            'forecast_m3': float(s.forecast_m3 or 0),
            'user_safety_stock': float(s.user_safety_stock or 0) if s.user_safety_stock is not None else None,
            'user_reorder_point': float(s.user_reorder_point or 0) if s.user_reorder_point is not None else None,
            'user_max_stock': float(s.user_max_stock or 0) if s.user_max_stock is not None else None,
            'ss_method': s.ss_method,
            'selected': bool(s.result_item.selected) if s.result_item else False,
            'auto_selected': bool(s.result_item.auto_selected) if s.result_item else False,
            # Причина исключения из матрицы (пусто, если SKU в матрице).
            'exclusion_reason': (s.result_item.exclusion_reason
                                 if s.result_item else ''),
            # Core significance, produced by the optimization run. None means the
            # article was never placed by the sweep - not a weak article.
            'core_significance': (s.result_item.core_significance
                                  if s.result_item else None),
            'core_significance_base': (s.result_item.core_significance_base
                                       if s.result_item else None),
            # Local demand index: division sales vs group sales within the same
            # (series, group, size) combination. Null means either no sales in
            # the division (bad indicator) or no sales in the group at all.
            'local_demand_index': (s.result_item.local_demand_index
                                   if s.result_item else None),
            'mapes': {mname: mape_map.get(mname) for mname in MODEL_ORDER},
        })

    # Manual correction filter (mirrors the optimization tab's f_correction):
    # a row is "corrected" when the final matrix decision differs from the
    # algorithm's automatic selection.
    f_correction = request.GET.get('f_correction', '').strip()
    if f_correction in ('yes', 'no'):
        rows = [r for r in rows
                if ((r['selected'] != r['auto_selected']) == (f_correction == 'yes'))]

    page = int(request.GET.get('page', '1'))
    page_size = int(request.GET.get('page_size', '150'))
    if page < 1: page = 1
    if page_size < 1 or page_size > 500: page_size = 150

    # Soft-pin: jump to the page containing the requested SKU (preserving the
    # current sort & filters) so a selected article is visible on return.
    pin_sku = request.GET.get('pin_sku')
    if pin_sku:
        try:
            pin_id = int(pin_sku)
            for i, r in enumerate(rows):
                if r['sku_id'] == pin_id:
                    page = i // page_size + 1
                    break
        except (ValueError, TypeError):
            pass

    start = (page - 1) * page_size
    end = start + page_size
    rows_page = rows[start:end]
    total = len(rows)

    return JsonResponse({
        'rows': rows_page,
        'models': MODEL_ORDER,
        'total': total,
        'page': page,
        'pages': (total + page_size - 1) // page_size if page_size else 1,
        'updated_at': (task.model_comparison or {}).get('updated_at'),
        'pin_sku': pin_sku if pin_sku else None, 'pin_page': page if pin_sku else None,
    })


def standards_model_comparison(request, task_id):
    """API: returns the saved model-comparison summary (mean MAPE per model)."""
    from apps.assortment.models import AssortmentTask
    task = get_object_or_404(AssortmentTask, pk=task_id)
    if not _owns_task(request.user, task):
        return _forbidden(task_id)
    mc = task.model_comparison or {}
    return JsonResponse({
        'models': mc.get('models', []),
        'updated_at': mc.get('updated_at'),
    })


def _calculate_all_standards(task, recalculate=False):
    """Calculate storage standards (safety stock, ROP, max) for ALL SKUs in the assortment.

    Pipeline (per SKU):
      1. Aggregate sales into months, clean outliers (smoothing_percentile).
      2. Build forecast with 8 models (run_forecasting); pick best by WAPE (backtest 3 last months).
      3. Apply GROUP seasonal multiplier (compute_group_seasonal) to the chosen model's forecast.
      4. Estimate average daily demand -> coverage.
      5. Safety stock: parametric (service_level, lead_time) or empirical (safety_stock_percentile).
      6. ROP = safety_stock + avg_daily_forecast * lead_time_days.
      7. Max stock = safety_stock + forecast_for_coverage (rounded to pallet / per-unit rounding).
      New products are calculated exactly like any other SKU (history sliced at first stock date).
    """
    from apps.nomenclature.models import SKU
    from apps.sales.models import SalesHistory
    from apps.stock.models import StockLevel
    from apps.assortment.models import AssortmentTask, AssortmentResultItem
    from collections import defaultdict
    from django.db.models import Min
    from datetime import datetime as dt
    from dateutil.relativedelta import relativedelta
    import numpy as np
    import warnings
    warnings.filterwarnings('ignore')

    existing = AssortmentStandard.objects.filter(task=task)
    if existing.exists() and not recalculate:
        return None

    # Preserve the FULL set of SKUs currently in the matrix (not just the
    # selected ones) so a norms recalculation does not wipe unselected rows
    # or the entire optimization. Keep each row's `selected` flag so manual
    # corrections survive the recalculation.
    # The SKU universe MUST come from AssortmentResultItem (the optimization
    # result) — that is the single source of truth for which SKUs belong to
    # this task. Using AssortmentStandard here would narrow the set to only
    # SKUs that survived a previous norms recalculation.
    existing_rows = AssortmentStandard.objects.filter(task=task)
    if AssortmentResultItem.objects.filter(task=task).exists():
        selected_skus = set(AssortmentResultItem.objects.filter(task=task).values_list('sku_id', flat=True))
    else:
        selected_skus = set(existing_rows.values_list('sku_id', flat=True))
    # Matrix flags (selected/auto_selected) now live on AssortmentResultItem
    # (SSOT), not on AssortmentStandard. They are resolved below from the
    # result items; initialise empty so the SSOT/fallback blocks can fill them.
    selected_set = set()
    auto_set = set()
    if not selected_skus:
        # Fallback: read from task result (optimization output)
        result = task.result or {}
        selected_skus = set(result.get('selected_skus', []))

    # The optimization result (AssortmentResultItem) is the single source of
    # truth for the matrix. Read selected/auto_selected from there; fall back to
    # the saved standards if the result items were not populated (e.g. older tasks
    # recalculated before this became the source of truth).
    if AssortmentResultItem.objects.filter(task=task).exists():
        opt_items = {it.sku_id: it for it in AssortmentResultItem.objects.filter(task=task)}
        selected_set = {sid for sid, it in opt_items.items() if it.selected}
        auto_set = {sid for sid, it in opt_items.items() if it.auto_selected}
    elif not existing_rows.exists():
        # First calculation on a task without optimization result items:
        # everything in selected_skus is considered active (auto == selected).
        selected_set = set(selected_skus)
        auto_set = set(selected_skus)
    in_matrix = {sid: (sid in selected_set) for sid in selected_skus}
    # Manual correction = the final matrix decision differs from the algorithm's
    # automatic selection.
    manually_corrected = {sid: ((sid in selected_set) != (sid in auto_set)) for sid in selected_skus}

    # Full universe for the norms table: the ACTIVE assortment that has EVER sold
    # in this division (plus anything already in the optimization result). This
    # keeps the displayed list COMPLETE — non-matrix SKUs are NOT excluded.
    # Norms are still computed only for the matrix (see in_matrix / the
    # zeroed-out branch below), so this does not change what gets a forecast.
    # Use the full SKU universe from AssortmentResultItem (optimization result).
    # Do NOT narrow it to "ever sold AND active" — that would drop SKUs that
    # have stock but no sales, and the SKU list would differ between the
    # optimization document and the norms document.
    # selected_skus is already set above from AssortmentResultItem.

    params = task.params or {}
    date_from = params.get('date_from')
    date_to = params.get('date_to')
    if isinstance(date_from, str) and date_from:
        date_from = dt.strptime(date_from, '%Y-%m-%d').date()
    else:
        date_from = None
    if isinstance(date_to, str) and date_to:
        date_to = dt.strptime(date_to, '%Y-%m-%d').date()
    else:
        date_to = None


    abc_div = (task.result or {}).get('abc_div', {})

    from apps.core.models import SystemSetting
    def get_setting(key, default):
        try:
            return SystemSetting.objects.get(key=key, scope='global').value
        except:
            return default

    def get_division_setting(key, default):
        try:
            return SystemSetting.objects.get(key=key, scope='global').value
        except:
            return default

    service_level = float(get_setting('service_level', 95)) / 100
    # Read division-specific settings, fallback to global defaults
    default_lead_time = int(get_division_setting(f'lead_time_{task.division}', get_setting('lead_time_days', 21)))
    new_product_months = int(get_setting('new_product_months', 12))
    # ADI/CV thresholds (configurable)
    cv_threshold = float(get_setting('cv_threshold', 0.5))
    adi_threshold = float(get_setting('adi_threshold', 21))
    # Smoothing percentile for outlier daily-sales capping (nearest-rank, non-zero days)
    smoothing_percentile = float(get_setting('smoothing_percentile', 95))
    # Rounding threshold for pallet rounding
    rounding_threshold = float(get_setting('rounding_threshold', 0.5))
    # Thresholds handed to the safety-stock method auto-selector so it uses
    # the SAME values as the demand_type classification above.
    ss_config = {'cv_threshold': cv_threshold, 'adi_threshold': adi_threshold}
    # Which forecast models get the product-group seasonal multiplier applied to
    # their chosen forecast. Holt-Winters is always seasonal (its checkbox is locked
    # on in settings); Holt and the others are opt-in via the same setting.
    seasonal_models = get_setting('forecast_models_seasonal', 'holt_winters')
    if isinstance(seasonal_models, str):
        seasonal_models = [m.strip() for m in seasonal_models.split(',') if m.strip()]

    # Units of measure for which stocks must be rounded (safety_stock & rop to
    # whole units, max_stock multiple of the box). Loaded once per calculation.
    try:
        from apps.nomenclature.models import UnitRoundingSetting
        units_to_round = set(
            UnitRoundingSetting.objects.filter(round=True).values_list('unit', flat=True)
        )
    except Exception:
        units_to_round = set()

    # The SKU universe MUST match the optimization document exactly: take every
    # SKU present in AssortmentResultItem, without filtering on is_active /
    # discontinued. The optimization keeps inactive and discontinued articles
    # (they may have sales or stock), so filtering here would make the norms
    # document lose rows the user sees in the optimization document.
    all_skus = list(SKU.objects.filter(
        id__in=selected_skus
    ).select_related('business_line', 'product_group'))

    monthly_sales = defaultdict(lambda: defaultdict(float))
    # Daily sales per SKU for ADI/CV calculation
    daily_sales_by_sku = defaultdict(dict)
    # Order-level rows per SKU (for the order-based safety stock below)
    _impl_source_rows = defaultdict(list)
    # Get channels filter from task params
    channels = params.get('channels')

    # Calculation contour: same as the assortment matrix. With
    # use_head_division the norms are computed over the whole head division
    # (all warehouses whose head_division == task.division), otherwise over
    # the physical division only. Safety stock is computed on this contour.
    _use_head_ss = bool(params.get('use_head_division', True))
    _head_phys_divs = []
    if _use_head_ss:
        from apps.warehouses.models import Warehouse as _WhSS
        _head_phys_divs = sorted(set(
            _WhSS.objects.filter(head_division=task.division).values_list('division', flat=True)
        ))
        if not _head_phys_divs:
            _head_phys_divs = [task.division]

    def _contour_filter(qs):
        if _use_head_ss:
            return qs.filter(warehouse__head_division=task.division)
        return qs.filter(warehouse__division=task.division)

    if date_from and date_to:
        sales_qs = _contour_filter(SalesHistory.objects.filter(
            sku_id__in=selected_skus,
            date__gte=date_from, date__lte=date_to,
        ))
        if channels:
            sales_qs = sales_qs.filter(channel__in=channels)
        sales_qs = sales_qs.values('sku_id', 'date', 'quantity', 'order_number')
        for s in sales_qs:
            month_key = s['date'].strftime('%Y-%m')
            monthly_sales[s['sku_id']][month_key] += float(s['quantity'])
            date_key = str(s['date'])
            daily_sales_by_sku[s['sku_id']][date_key] = daily_sales_by_sku[s['sku_id']].get(date_key, 0) + float(s['quantity'])
            _impl_source_rows[s['sku_id']].append({
                'order_number': s.get('order_number'),
                'date': s['date'],
                'quantity': s['quantity'],
            })

    # Total quantity & revenue per SKU over the whole selected period (for table display)
    period_totals = defaultdict(lambda: {'qty': 0.0, 'rev': 0.0})
    if date_from and date_to:
        agg_qs = _contour_filter(SalesHistory.objects.filter(
            sku_id__in=selected_skus,
            date__gte=date_from, date__lte=date_to,
        ))
        if channels:
            agg_qs = agg_qs.filter(channel__in=channels)
        from django.db.models import Sum
        for row in agg_qs.values('sku_id').annotate(
            qty=Sum('quantity'), rev=Sum('revenue')
        ):
            period_totals[row['sku_id']]['qty'] = float(row['qty'] or 0)
            period_totals[row['sku_id']]['rev'] = float(row['rev'] or 0)

    # Save raw daily sales before median cleaning (for avg_daily_sales display)
    raw_daily_sales_by_sku = {sid: dict(sales) for sid, sales in daily_sales_by_sku.items()}

    # Clean outlier daily sales using Tukey's upper fence (replace by median), k=3
    from .safety_stock import clean_sales_by_tukey_upper_median
    for sid in daily_sales_by_sku:
        daily_sales_by_sku[sid] = clean_sales_by_tukey_upper_median(daily_sales_by_sku[sid], 3.0)

    # Rebuild monthly_sales from cleaned daily data (for forecasting)
    monthly_sales_cleaned = defaultdict(lambda: defaultdict(float))
    for sid, daily in daily_sales_by_sku.items():
        for date_str, qty in daily.items():
            month_key = date_str[:7]  # "2025-07-01" → "2025-07"
            monthly_sales_cleaned[sid][month_key] += qty

    # Fill a continuous monthly series: keep empty months as zeros.
    # At the MONTH aggregation level we must NOT drop zero-sales months
    # (only the DAILY level may drop them, via median cleaning). Without this,
    # intermittent-demand models (Croston/SBA/TSB) and Holt/Holt-Winters see a
    # gap-ridden, index-shifted series and produce biased forecasts.
    if date_from and date_to:
        from dateutil.relativedelta import relativedelta
        cur = date_from.replace(day=1)
        end = date_to.replace(day=1)
        all_month_keys = []
        while cur <= end:
            all_month_keys.append(cur.strftime('%Y-%m'))
            cur += relativedelta(months=1)
        for sid in monthly_sales_cleaned:
            for mk in all_month_keys:
                monthly_sales_cleaned[sid].setdefault(mk, 0.0)

    # Get production calendar for the TASK division (e.g. «Орел»).
    # The norm is calculated for this division: sales may come from the
    # whole head division, but the timeline (working days, lead-time
    # windows, ADI gaps) is the task division's own calendar. Orders dated
    # on non-working days are mapped to the next working day in SS.
    # Fallback (no calendar): all dates in range.
    from apps.core.models import ProductionCalendar
    working_days_qs = ProductionCalendar.objects.filter(
        division=task.division, is_work_day=True
    )
    if date_from:
        working_days_qs = working_days_qs.filter(date__gte=date_from)
    if date_to:
        working_days_qs = working_days_qs.filter(date__lte=date_to)
    working_days = sorted(set(str(d) for d in working_days_qs.values_list('date', flat=True)))
    # If no calendar configured, use all dates in range as working days (fallback)
    if not working_days and date_from and date_to:
        from datetime import timedelta
        current = date_from if isinstance(date_from, type(date_from)) else date_from
        end = date_to if isinstance(date_to, type(date_to)) else date_to
        while current <= end:
            working_days.append(str(current))
            current += timedelta(days=1)

    # Order implementations for safety stock: (order_number x sku), head
    # contour, then inclusive-IQR outliers REMOVED with the task's iqr_k
    # (same rule as the assortment cleaning that built the matrix).
    from .safety_stock import build_order_implementations, clean_order_implementations
    _impl_by_sku = build_order_implementations(_impl_source_rows)
    _ss_iqr_k = float(params.get('iqr_k', 3.0) or 3.0)
    _impl_cleaned_by_sku, _impl_removed_by_sku = clean_order_implementations(
        _impl_by_sku, k=_ss_iqr_k
    )



    # Effective window start per SKU: slide the forecast / demand / safety-stock
    # window for items that first received stock MID-period (so we don't feed
    # zero-filled months before their arrival into the forecast). Read the
    # precomputed first-stock dates from the optimization result (single source).
    fsd_raw = (task.result or {}).get('first_stock_dates') or {}
    first_stock_dates = {int(k): str(v) for k, v in fsd_raw.items()} if fsd_raw else {}
    history_start = (task.result or {}).get('history_start')
    sku_eff_from = {}  # sid -> 'YYYY-MM-DD' effective start (or absent = no slide)
    for sid in selected_skus:
        fd = first_stock_dates.get(sid)
        if not fd:
            continue
        # Already had stock at the very start of loaded history -> established item,
        # even if sales only began later in the chosen window. No slide.
        if history_start and fd <= str(history_start):
            continue
        # First stock within the chosen calculation window -> slide window to that month.
        if date_from and date_to and str(date_from) <= fd <= str(date_to):
            sku_eff_from[sid] = fd[:7] + '-01'
    # Drop months before the effective start from the monthly series for slid SKUs.
    for sid, eff in sku_eff_from.items():
        ms = monthly_sales_cleaned.get(sid)
        if ms:
            for mk in list(ms.keys()):
                if mk < eff[:7]:
                    ms.pop(mk, None)

    from .forecasting import run_forecasting, compute_group_seasonal
    from .safety_stock import calculate_cv_daily, calculate_adi_daily, calculate_safety_stock

    # Calculate seasonal indices per product group (for Holt-Winters).
    # Uses the shared utility so the UI and background task compute identical indices.
    seasonal_rows = []
    for sid, monthly in monthly_sales_cleaned.items():
        sku_obj = next((s for s in all_skus if s.id == sid), None)
        if sku_obj and sku_obj.product_group_id:
            seasonal_rows.append((sid, sku_obj.product_group_id, monthly))
    group_seasonal = compute_group_seasonal(seasonal_rows)

    # Preserve is_new from existing rows — new-product flag depends only on
    # first stock date, not on matrix membership or include_new setting.
    existing_is_new = {
        r['sku_id']: r['is_new']
        for r in AssortmentStandard.objects.filter(task=task)
        .values('sku_id', 'is_new')
    }
    AssortmentStandard.objects.filter(task=task).delete()
    batch = []
    # Accumulator for mean MAPE per forecasting model (model -> [sum, count])
    model_mape_acc = {}
    # Batch of per-SKU MAPE rows for the model-comparison matrix
    model_mape_batch = []

    def safe_round(val, decimals=2):
        try:
            import math
            v = float(val)
            if math.isnan(v) or math.isinf(v):
                return 0
            return round(v, decimals)
        except (ValueError, TypeError, ArithmeticError):
            return 0

    def round_to_pallet(value, pallet_size, threshold=0.5):
        """Round value up to nearest pallet size based on threshold."""
        if pallet_size <= 0:
            return value
        units = value / pallet_size
        remainder = units - int(units)
        if remainder >= threshold:
            return (int(units) + 1) * pallet_size
        else:
            return int(units) * pallet_size

    # Seasonality configuration for the forecast (group-level, applied inside
    # run_forecasting -- never per-SKU). The production months are the first
    # `horizon` calendar months AFTER the chosen period end (anchor = date_to),
    # so f1/f2/f3 always carry the group's seasonal coefficient of those months.
    # Stored as a comma-separated string in SystemSetting -> split into a list.
    _sm_raw = get_setting('forecast_models_seasonal', 'holt_winters') or 'holt_winters'
    if isinstance(_sm_raw, str):
        seasonal_models = [x.strip() for x in _sm_raw.split(',') if x.strip()]
    elif isinstance(_sm_raw, list):
        seasonal_models = _sm_raw
    else:
        seasonal_models = ['holt_winters']
    _horizon = 3
    if date_to is not None:
        production_month_indices = [
            (date_to.month - 1 + i) % 12 for i in range(1, _horizon + 1)
        ]
    else:
        production_month_indices = None

    for sku in all_skus:
        sid = sku.id
        # SKUs not in the matrix (after correction) are kept in the list but
        # excluded from calculation: grayed out, zero forecast and zero norms.
        if not in_matrix.get(sid, False):
            batch.append(AssortmentStandard(
                task=task, sku=sku,
                is_new=existing_is_new.get(sid, False),
                # ABC is an attribute of the active assortment, not of matrix
                # membership: an active SKU keeps its class (A/B/C/New) even when
                # it is outside the matrix. Only a SKU with no class in the
                # optimization result stays blank.
                abc_div=abc_div.get(str(sid), ''),
                demand_type='', adi=0, cv2=0,
                forecast_model='-', mape=0,
                forecast_m1=0, forecast_m2=0, forecast_m3=0,
                safety_stock=0, reorder_point=0, max_stock=0,
                avg_daily_sales=0, avg_daily_forecast=0,
                # No forecast/norms outside the matrix, but the factual
                # period totals (qty/revenue) are still shown.
                period_sales_qty=safe_round(period_totals.get(sid, {}).get('qty', 0), 3),
                period_revenue=safe_round(period_totals.get(sid, {}).get('rev', 0), 2),
                lead_time_days=21, coverage_period_days=45,
                ss_method='none',
                allowed_shipment_in_boxes=sku.allowed_shipment_in_boxes or False,
                standard_package_size=safe_round(float(sku.standard_package_size or 0), 2),
                box_package_size=safe_round(float(sku.box_package_size or 0), 2),
            ))
            continue
        # Use cleaned monthly data for forecasting (per document requirement)
        history = [monthly_sales_cleaned[sid][k] for k in sorted(monthly_sales_cleaned[sid].keys())] if sid in monthly_sales_cleaned else []

        # Calculate CV and ADI using daily sales + working days calendar.
        # For SKUs whose stock window was slid (new mid-period arrivals), use
        # only working days from the effective start so zero-filled pre-arrival
        # days don't distort the demand profile.
        _eff = sku_eff_from.get(sid)
        _wd = [d for d in working_days if d >= _eff] if (_eff and working_days) else working_days
        daily_sales = daily_sales_by_sku.get(sid, {})
        cv = calculate_cv_daily(daily_sales, _wd) if _wd else 0
        adi = calculate_adi_daily(daily_sales, _wd) if _wd else 0
        cv2 = cv * cv

        if cv < cv_threshold and adi < adi_threshold: demand_type = 'Smooth'
        elif cv >= cv_threshold and adi < adi_threshold: demand_type = 'Erratic'
        elif cv < cv_threshold and adi >= adi_threshold: demand_type = 'Intermittent'
        else: demand_type = 'Lumpy'

        best_model = '-'
        mape = 0
        forecast_values = [0, 0, 0]
        if len(history) >= 4:
            try:
                # Get seasonal indices from product group (if available)
                seasonal = group_seasonal.get(sku.product_group_id, None)
                _test_months = min(3, len(history) // 4)
                # Calendar month indices of the LAST `_test_months` months of the
                # chosen period (for the backtest WAPE), and of the first `horizon`
                # months AFTER the period (for production). Seasonal shape is applied
                # to opted-in models inside run_forecasting using these indices.
                _months_sorted = sorted(monthly_sales_cleaned.get(sid, {}).keys())
                # Calendar month indices of the LAST `_test_months` months of the
                # chosen period (these are the backtest hold-out months).
                _test_idx = [
                    (int(_months_sorted[-(_test_months - i)].split('-')[1]) - 1)
                    for i in range(_test_months)
                ] if _months_sorted else []
                best_model, results = run_forecasting(
                    history,
                    test_months=_test_months,
                    horizon=3,
                    seasonal_indices=seasonal,
                    seasonal_models=seasonal_models,
                    test_month_indices=_test_idx,
                    production_month_indices=production_month_indices,
                )
                if best_model is None:
                    # No model produced a valid forecast
                    best_model = 'нет данных'
                    forecast_values = [0, 0, 0]
                    mape = 0
                else:
                    mape = results[best_model]['wape'] * 100
                    forecast_values = results[best_model]['forecast']
# Aggregate mean MAPE per model across all SKUs (used by the
                # "Модели" tab to compare forecasting models). WAPE==0 (flat
                # series) or inf/None (model failed on this series) is skipped
                # for the average, but the model itself is always kept in the
                # accumulator so it still appears in the comparison (as "н/д"
                # if no finite WAPE was observed).
                for _mname, _mres in results.items():
                    _acc = model_mape_acc.setdefault(_mname, [0.0, 0])
                    _mw = _mres.get('wape')
                    if _mw is None or _mw == 0 or _mw == float('inf'):
                        continue
                    _acc[0] += _mw * 100
                    _acc[1] += 1
                    # Per-SKU MAPE row for the comparison matrix (skip inf/None)
                    model_mape_batch.append(AssortmentModelMape(
                        task=task, sku=sku, model=_mname, mape=round(_mw * 100, 2)
                    ))
            except:
                pass

        # Read lead time for this SKU (division + shipping_place)
        shipping_place = sku.shipping_place or ''
        lead_time_days = int(get_setting(
            f'lead_time_{task.division}_{shipping_place}', default_lead_time
        ))

        # Safety stock from ORDER implementations (order x sku) on the
        # head-division contour. Outlier implementations were already
        # removed above with the task's iqr_k (matrix cleaning rule).
        # For slid SKUs, restrict orders/working days from the effective
        # start so pre-arrival zeros do not pad the history.
        from .safety_stock import calculate_safety_stock_orders
        _impl_items = _impl_cleaned_by_sku.get(sid, [])
        if _eff:
            _impl_items = [(d, q) for d, q in _impl_items if d >= _eff]
        _wd_ss = [d for d in working_days if d >= _eff] if (_eff and working_days) else working_days
        ss_result = calculate_safety_stock_orders(
            _impl_items, _wd_ss, lead_time_days, service_level, config=ss_config
        )
        safety_stock = ss_result['safety_stock']
        # Map internal method name to stored value
        _m = ss_result.get('method', 'none')
        ss_method = 'statistical' if _m == 'parametric' else ('empirical' if _m == 'empirical' else 'none')

        # Average daily sales from RAW data (all days in period, before median cleaning)
        raw_daily_sales = raw_daily_sales_by_sku.get(sid, {})
        if raw_daily_sales and date_from and date_to:
            total_raw = sum(raw_daily_sales.values())
            num_days = (date_to - date_from).days + 1
            avg_daily_sales = total_raw / num_days if num_days > 0 else 0
        else:
            avg_daily_sales = 0

        # Coverage period for this SKU's ABC class. A SKU outside the active
        # assortment has no class -> use the default coverage (45 days) rather
        # than silently treating it as class A.
        _abc_for_coverage = abc_div.get(str(sid))
        coverage_period_days = int(get_division_setting(
            f'coverage_{task.division}_{_abc_for_coverage}', 45
        )) if _abc_for_coverage else 45
        pkg_size = float(sku.standard_package_size or 0)
        is_new_sku = existing_is_new.get(sid, False)

        # New products are now calculated with the SAME norms as every other
        # SKU (no pallet-only fallback). Keep a minimal guard only for SKUs that
        # produced NO valid forecast at all ('нет данных') -> safe pallet default.
        if best_model == 'нет данных':
            safety_stock = 0
            ss_method = 'none'
            rop = 0
            max_stock = pkg_size  # One pallet (no forecast -> safe default)
            avg_daily_forecast = 0
        else:
            # Working days in a typical month (from calendar)
            if working_days and date_from:
                from datetime import timedelta
                month_end = date_from + timedelta(days=30)
                date_from_str = str(date_from)
                month_end_str = str(month_end)
                wd_in_month = len([d for d in working_days if date_from_str <= d <= month_end_str])
                if wd_in_month == 0:
                    wd_in_month = 22  # fallback
            else:
                wd_in_month = 22  # fallback

            # Average daily forecast (monthly forecast / working days in month)
            avg_daily_forecast = forecast_values[0] / wd_in_month if wd_in_month else 0

            # ROP: forecast for lead time in working days + safety stock
            lead_time_wd = min(lead_time_days, len(_wd_ss)) if _wd_ss else lead_time_days
            forecast_sum_lt = avg_daily_forecast * lead_time_wd
            rop = forecast_sum_lt + safety_stock

            # Max stock: round forecast to pallet, then add safety stock
            forecast_for_coverage = avg_daily_forecast * coverage_period_days
            if pkg_size > 0:
                forecast_for_coverage = round_to_pallet(forecast_for_coverage, pkg_size, rounding_threshold)
                # Minimum 1 pallet if forecast > 0
                if forecast_for_coverage == 0 and avg_daily_forecast > 0:
                    forecast_for_coverage = pkg_size
            max_stock = safety_stock + forecast_for_coverage

            # Per-unit rounding (whole units / box multiple) for chosen units.
            if sku.unit_of_measure in units_to_round:
                import math
                # safety_stock & rop -> ceiling to a whole unit
                safety_stock = math.ceil(safety_stock) if safety_stock > 0 else 0
                rop = math.ceil(rop) if rop > 0 else 0
                # max_stock -> multiple of the box when the box is a whole number
                # of these units; otherwise also a whole unit
                box = float(sku.box_package_size or 0)
                if box > 0 and float(box).is_integer():
                    max_stock = math.ceil(max_stock / box) * box if max_stock > 0 else 0
                else:
                    max_stock = math.ceil(max_stock) if max_stock > 0 else 0

        batch.append(AssortmentStandard(
            task=task, sku=sku,
            is_new=is_new_sku,
            abc_div=abc_div.get(str(sid), ''),
            demand_type=demand_type, adi=safe_round(adi, 2), cv2=safe_round(cv2, 4),
            forecast_model=best_model, mape=safe_round(mape, 2),
            forecast_m1=safe_round(forecast_values[0], 2),
            forecast_m2=safe_round(forecast_values[1], 2),
            forecast_m3=safe_round(forecast_values[2], 2),
            safety_stock=safe_round(safety_stock, 2),
            reorder_point=safe_round(rop, 2), max_stock=safe_round(max_stock, 2),
            avg_daily_sales=safe_round(avg_daily_sales, 3),
            avg_daily_forecast=safe_round(avg_daily_forecast, 3),
            period_sales_qty=safe_round(period_totals.get(sid, {}).get('qty', 0), 3),
            period_revenue=safe_round(period_totals.get(sid, {}).get('rev', 0), 2),
            lead_time_days=lead_time_days, coverage_period_days=coverage_period_days,
            ss_method=ss_method,
            allowed_shipment_in_boxes=sku.allowed_shipment_in_boxes or False,
            standard_package_size=safe_round(float(sku.standard_package_size or 0), 2),
            box_package_size=safe_round(float(sku.box_package_size or 0), 2),
        ))

    # De-duplicate the batch by sku_id (defensive: a SKU must appear once per
    # task) and ensure the table is clean before insert so bulk_create never
    # hits the (task_id, sku_id) unique constraint.
    seen = set()
    deduped = []
    for row in batch:
        if row.sku_id in seen:
            continue
        seen.add(row.sku_id)
        deduped.append(row)
    batch = deduped
    with transaction.atomic():
        AssortmentStandard.objects.filter(task=task).delete()
        AssortmentStandard.objects.bulk_create(batch)

    # Link each fresh standards row to its single-source-of-truth matrix item
    # (AssortmentResultItem). If a result item is missing (e.g. stale task),
    # create one from the computed selection so the FK is never dangling.
    ari_by_sku = {it.sku_id: it for it in AssortmentResultItem.objects.filter(task=task)}
    to_update = []
    for std in AssortmentStandard.objects.filter(task=task):
        ari = ari_by_sku.get(std.sku_id)
        if ari is None:
            ari = AssortmentResultItem.objects.create(
                task=task, sku_id=std.sku_id,
                selected=(std.sku_id in selected_set),
                auto_selected=(std.sku_id in auto_set),
                comment=std.comment or '',
                # Snapshot of the active assortment, same as in the optimization
                # calculation: the document must keep the count it was built with.
                is_active_assortment=bool(getattr(std.sku, 'is_active', False)),
            )
            ari_by_sku[std.sku_id] = ari
        if std.result_item_id != ari.id:
            std.result_item = ari
            to_update.append(std)
    # One bulk UPDATE instead of one SAVE per row (was 3716 individual UPDATEs).
    if to_update:
        AssortmentStandard.objects.bulk_update(to_update, ['result_item'])

    # Per-SKU MAPE matrix: replace old rows for this task, then bulk insert.
    with transaction.atomic():
        AssortmentModelMape.objects.filter(task=task).delete()
        if model_mape_batch:
            AssortmentModelMape.objects.bulk_create(model_mape_batch, batch_size=2000)

    # Keep the model-comparison summary (mean MAPE per model, sorted) as
    # metadata for column headers / quick overview on the "Модели" tab.
    comparison = []
    for _mname, (_sum, _cnt) in model_mape_acc.items():
        comparison.append({
            'model': _mname,
            'mape': round(_sum / _cnt, 2) if _cnt > 0 else None,
            'skus': _cnt,
        })
    comparison.sort(key=lambda x: (x['mape'] is not None, x['mape'] if x['mape'] is not None else 0))
    task.model_comparison = {
        'models': comparison,
        'updated_at': dt.now().isoformat(),
        'sku_count': len(model_mape_batch) // max(len(comparison), 1),
    }
    task.save(update_fields=['model_comparison'])

    return batch


def standards_calculation_api(request, task_id):
    """API: returns paginated data from saved standards."""
    from apps.assortment.models import AssortmentTask

    task = get_object_or_404(AssortmentTask, pk=task_id)
    if not _owns_task(request.user, task):
        return _forbidden(task_id)

    page = int(request.GET.get('page', 1))
    page_size = int(request.GET.get('page_size', 100))
    sort = request.GET.get('sort', 'exchange_code')
    order = request.GET.get('order', 'asc')
    search = request.GET.get('search', '').strip()
    offset = (page - 1) * page_size

    # Soft-pin: jump to the page that contains the requested SKU (preserving the
    # current sort & filters) so a selected article becomes visible on return
    # from the other tab. The row stays in its sorted position — we only move
    # the page window, never reorder the result set.
    pin_sku = request.GET.get('pin_sku')
    if pin_sku:
        try:
            pin_id = int(pin_sku)
            pin_qs = AssortmentStandard.objects.filter(task=task).select_related(
                'sku', 'sku__product_group', 'sku__business_line', 'result_item')
            if search:
                pin_qs = pin_qs.filter(
                    Q(sku__name__icontains=search) | Q(sku__article__icontains=search)
                    | Q(sku__exchange_code__icontains=search)
                    | Q(sku__collection__icontains=search) | Q(sku__series__icontains=search))
            for param, field in [
                ('f_bl', 'sku__business_line__name'), ('f_pg', 'sku__product_group__name'),
                ('f_segment', 'sku__price_segment'), ('f_surface', 'sku__surface_type'),
                ('f_colour', 'sku__colour'), ('f_series', 'sku__series'), ('f_size', 'sku__size'),
                ('f_article', 'sku__article'), ('f_uom', 'sku__unit_of_measure'),
                ('f_shipping_place', 'sku__shipping_place'), ('f_model', 'forecast_model'),
            ]:
                val = request.GET.get(param, '').strip()
                if val:
                    pin_qs = pin_qs.filter(**{field: val})
            for get_min, get_max, field in [
                ('f_revenue_min', 'f_revenue_max', 'period_revenue'),
                ('f_qty_min', 'f_qty_max', 'period_sales_qty'),
            ]:
                vmin = request.GET.get(get_min, '').strip()
                vmax = request.GET.get(get_max, '').strip()
                if vmin:
                    pin_qs = pin_qs.filter(**{f'{field}__gte': float(vmin)})
                if vmax:
                    pin_qs = pin_qs.filter(**{f'{field}__lte': float(vmax)})
            f_new = request.GET.get('f_new', '')
            if f_new == 'yes': pin_qs = pin_qs.filter(is_new=True)
            elif f_new == 'no': pin_qs = pin_qs.filter(is_new=False)
            f_abc = request.GET.get('f_abc', '')
            if f_abc: pin_qs = pin_qs.filter(abc_div=f_abc)
            f_demand = request.GET.get('f_demand', '')
            if f_demand: pin_qs = pin_qs.filter(demand_type=f_demand)
            f_boxes = request.GET.get('f_boxes', '')
            if f_boxes == 'yes': pin_qs = pin_qs.filter(allowed_shipment_in_boxes=True)
            elif f_boxes == 'no': pin_qs = pin_qs.filter(allowed_shipment_in_boxes=False)
            f_ss = request.GET.get('f_ss_method', '')
            if f_ss in ('statistical', 'empirical', 'none'):
                pin_qs = pin_qs.filter(ss_method=f_ss)
            f_in_matrix = request.GET.get('f_in_matrix', '')
            if f_in_matrix == 'yes': pin_qs = pin_qs.filter(result_item__selected=True)
            elif f_in_matrix == 'no': pin_qs = pin_qs.filter(result_item__selected=False)
            f_in_matrix_orig = request.GET.get('f_in_matrix_orig', '')
            if f_in_matrix_orig == 'yes': pin_qs = pin_qs.filter(result_item__auto_selected=True)
            elif f_in_matrix_orig == 'no': pin_qs = pin_qs.filter(result_item__auto_selected=False)
            # Significance bands, matching the document table and its colours.
            # 'Без значения' is separate: unscored is not the same as weak.
            f_significance = request.GET.get('f_significance', '').strip()
            if f_significance == 'Ядро (≤50%)':
                pin_qs = pin_qs.filter(result_item__core_significance__isnull=False,
                                       result_item__core_significance__lte=50)
            elif f_significance == 'Значимая (51–70%)':
                pin_qs = pin_qs.filter(result_item__core_significance__gt=50,
                                       result_item__core_significance__lte=70)
            elif f_significance == 'Заметная (71–85%)':
                pin_qs = pin_qs.filter(result_item__core_significance__gt=70,
                                       result_item__core_significance__lte=85)
            elif f_significance == 'Слабая (86–95%)':
                pin_qs = pin_qs.filter(result_item__core_significance__gt=85)
            elif f_significance == 'Без значения':
                pin_qs = pin_qs.filter(result_item__core_significance__isnull=True)
            # Filters mirrored from the optimization (assortment) tab
            f_active = request.GET.get('f_active', '').strip()
            if f_active == 'yes': pin_qs = pin_qs.filter(sku__is_active=True)
            elif f_active == 'no': pin_qs = pin_qs.filter(sku__is_active=False)
            f_flagship = request.GET.get('f_flagship', '').strip()
            if f_flagship == 'yes': pin_qs = pin_qs.filter(sku__flagship_collection=True)
            elif f_flagship == 'no': pin_qs = pin_qs.filter(sku__flagship_collection=False)
            f_collection = request.GET.get('f_collection', '').strip()
            if f_collection: pin_qs = pin_qs.filter(sku__collection=f_collection)
            from django.db.models import Q as _Q
            f_correction = request.GET.get('f_correction', '').strip()
            if f_correction in ('yes', 'no'):
                _differs = _Q(result_item__selected=True, result_item__auto_selected=False) | \
                           _Q(result_item__selected=False, result_item__auto_selected=True)
                if f_correction == 'yes': pin_qs = pin_qs.filter(_differs)
                else: pin_qs = pin_qs.exclude(_differs)
            # Sorting — reuse the ORM field mapping from the model-mape API
            sort_field = {
                'exchange_code': 'sku__exchange_code', 'article': 'sku__article', 'name': 'sku__name',
                'product_group': 'sku__product_group__name', 'business_line': 'sku__business_line__name',
                'collection': 'sku__collection', 'series': 'sku__series', 'collection_year': 'sku__collection_year',
                'size': 'sku__size', 'colour': 'sku__colour', 'surface_type': 'sku__surface_type',
                'price_segment': 'sku__price_segment', 'shipping_place': 'sku__shipping_place',
                'package_type': 'sku__package_type', 'unit_of_measure': 'sku__unit_of_measure',
                'unit_of_measure_ax': 'sku__unit_of_measure_ax',
                'is_new': 'is_new', 'flagship_collection': 'sku__flagship_collection', 'discontinued': 'sku__discontinued',
                'made_to_order': 'sku__made_to_order', 'is_active': 'sku__is_active',
                'allowed_shipment_in_boxes': 'allowed_shipment_in_boxes', 'abc_div': 'abc_div',
                'period_sales_qty': 'period_sales_qty', 'period_revenue': 'period_revenue', 'demand_type': 'demand_type',
                'adi': 'adi', 'cv2': 'cv2', 'coverage_period_days': 'coverage_period_days',
                'safety_stock': 'safety_stock', 'reorder_point': 'reorder_point', 'max_stock': 'max_stock',
                'demand_share': 'demand_share', 'lead_time_days': 'lead_time_days', 'avg_daily_sales': 'avg_daily_sales',
                'avg_daily_forecast': 'avg_daily_forecast', 'forecast_m1': 'forecast_m1', 'forecast_m2': 'forecast_m2',
                'forecast_m3': 'forecast_m3', 'user_safety_stock': 'user_safety_stock', 'user_reorder_point': 'user_reorder_point',
                'user_max_stock': 'user_max_stock', 'ss_method': 'ss_method',
                'result_item__selected': 'result_item__selected', 'result_item__auto_selected': 'result_item__auto_selected',
            }.get(sort, 'sku__exchange_code')
            order_prefix = '-' if order == 'desc' else ''
            pin_qs = pin_qs.order_by(f'{order_prefix}{sort_field}')
            ids = list(pin_qs.values_list('sku_id', flat=True))
            idx = ids.index(pin_id)
            page = idx // page_size + 1
            offset = (page - 1) * page_size
        except (ValueError, IndexError):
            pass

    qs = AssortmentStandard.objects.filter(task=task).select_related('sku', 'sku__business_line', 'sku__product_group')

    if search:
        qs = qs.filter(
            Q(sku__name__icontains=search) |
            Q(sku__article__icontains=search) |
            Q(sku__exchange_code__icontains=search) |
            Q(sku__collection__icontains=search) |
            Q(sku__series__icontains=search)
        )

    # Dynamic filters
    for param, field in [
        ('f_bl', 'sku__business_line__name'), ('f_pg', 'sku__product_group__name'),
        ('f_segment', 'sku__price_segment'), ('f_surface', 'sku__surface_type'),
        ('f_colour', 'sku__colour'), ('f_series', 'sku__series'), ('f_size', 'sku__size'),
        ('f_article', 'sku__article'),
        ('f_uom', 'sku__unit_of_measure'),
        ('f_shipping_place', 'sku__shipping_place'),
        ('f_model', 'forecast_model'),
    ]:
        val = request.GET.get(param, '').strip()
        if val:
            qs = qs.filter(**{field: val})

    # Numeric range filters for revenue & sales qty (period totals) — also applied to qs for correct total count
    for get_min, get_max, field in [
        ('f_revenue_min', 'f_revenue_max', 'period_revenue'),
        ('f_qty_min', 'f_qty_max', 'period_sales_qty'),
    ]:
        vmin = request.GET.get(get_min, '').strip()
        vmax = request.GET.get(get_max, '').strip()
        if vmin:
            qs = qs.filter(**{f'{field}__gte': float(vmin)})
        if vmax:
            qs = qs.filter(**{f'{field}__lte': float(vmax)})

    f_new = request.GET.get('f_new', '')
    if f_new == 'yes': qs = qs.filter(is_new=True)
    elif f_new == 'no': qs = qs.filter(is_new=False)

    f_abc = request.GET.get('f_abc', '')
    if f_abc: qs = qs.filter(abc_div=f_abc)

    f_demand = request.GET.get('f_demand', '')
    if f_demand: qs = qs.filter(demand_type=f_demand)

    f_boxes = request.GET.get('f_boxes', '')
    if f_boxes == 'yes': qs = qs.filter(allowed_shipment_in_boxes=True)
    elif f_boxes == 'no': qs = qs.filter(allowed_shipment_in_boxes=False)

    # Safety stock method filter (statistical / empirical / none) — applied to qs for correct total
    f_ss = request.GET.get('f_ss_method', '')
    if f_ss in ('statistical', 'empirical', 'none'):
        qs = qs.filter(ss_method=f_ss)

    # --- Filters mirrored from the optimization (assortment) tab ---
    f_active = request.GET.get('f_active', '').strip()
    if f_active == 'yes': qs = qs.filter(sku__is_active=True)
    elif f_active == 'no': qs = qs.filter(sku__is_active=False)

    f_flagship = request.GET.get('f_flagship', '').strip()
    if f_flagship == 'yes': qs = qs.filter(sku__flagship_collection=True)
    elif f_flagship == 'no': qs = qs.filter(sku__flagship_collection=False)

    f_collection = request.GET.get('f_collection', '').strip()
    if f_collection: qs = qs.filter(sku__collection=f_collection)

    # Additional SKU / standard attributes (hidden by default in the UI)
    f_is_active = request.GET.get('f_is_active', '').strip()
    if f_is_active == 'yes': qs = qs.filter(sku__is_active=True)
    elif f_is_active == 'no': qs = qs.filter(sku__is_active=False)
    f_discontinued = request.GET.get('f_discontinued', '').strip()
    if f_discontinued == 'yes': qs = qs.filter(sku__discontinued=True)
    elif f_discontinued == 'no': qs = qs.filter(sku__discontinued=False)
    f_made_to_order = request.GET.get('f_made_to_order', '').strip()
    if f_made_to_order == 'yes': qs = qs.filter(sku__made_to_order=True)
    elif f_made_to_order == 'no': qs = qs.filter(sku__made_to_order=False)
    f_collection_year = request.GET.get('f_collection_year', '').strip()
    if f_collection_year: qs = qs.filter(sku__collection_year=f_collection_year)
    f_package_type = request.GET.get('f_package_type', '').strip()
    if f_package_type: qs = qs.filter(sku__package_type=f_package_type)
    f_unit_of_measure_ax = request.GET.get('f_unit_of_measure_ax', '').strip()
    if f_unit_of_measure_ax: qs = qs.filter(sku__unit_of_measure_ax=f_unit_of_measure_ax)
    for get_min, get_max, field in [
        ('f_demand_value_min', 'f_demand_value_max', 'demand_value'),
        ('f_demand_share_min', 'f_demand_share_max', 'demand_share'),
        ('f_user_safety_stock_min', 'f_user_safety_stock_max', 'user_safety_stock'),
        ('f_user_reorder_point_min', 'f_user_reorder_point_max', 'user_reorder_point'),
        ('f_user_max_stock_min', 'f_user_max_stock_max', 'user_max_stock'),
        ('f_collection_year_min', 'f_collection_year_max', 'sku__collection_year'),
    ]:
        vmin = request.GET.get(get_min, '').strip()
        vmax = request.GET.get(get_max, '').strip()
        if vmin:
            qs = qs.filter(**{f'{field}__gte': float(vmin)})
        if vmax:
            qs = qs.filter(**{f'{field}__lte': float(vmax)})

    # Significance bands, matching the document table and its colours. 'Без значения'
    # is separate on purpose: unscored is not the same as weak.
    f_significance = request.GET.get('f_significance', '').strip()
    if f_significance == 'Ядро (≤50%)':
        qs = qs.filter(result_item__core_significance__isnull=False,
                       result_item__core_significance__lte=50)
    elif f_significance == 'Значимая (51–70%)':
        qs = qs.filter(result_item__core_significance__gt=50,
                       result_item__core_significance__lte=70)
    elif f_significance == 'Заметная (71–85%)':
        qs = qs.filter(result_item__core_significance__gt=70,
                       result_item__core_significance__lte=85)
    elif f_significance == 'Слабая (86–95%)':
        qs = qs.filter(result_item__core_significance__gt=85)
    elif f_significance == 'Без значения':
        qs = qs.filter(result_item__core_significance__isnull=True)

    # Local demand index bands, matching the document table and its colours.
    f_local_demand = request.GET.get('f_local_demand', '').strip()
    if f_local_demand == 'Нет в подразделении':
        qs = qs.filter(result_item__local_demand_index__isnull=True)
    elif f_local_demand == '≥ 1,5 (значительно лучше)':
        qs = qs.filter(result_item__local_demand_index__gte=1.5)
    elif f_local_demand == '1,2 – 1,5 (лучше)':
        qs = qs.filter(result_item__local_demand_index__gte=1.2,
                       result_item__local_demand_index__lt=1.5)
    elif f_local_demand == '0,8 – 1,2 (близко к группе)':
        qs = qs.filter(result_item__local_demand_index__gte=0.8,
                       result_item__local_demand_index__lt=1.2)
    elif f_local_demand == '0,5 – 0,8 (хуже)':
        qs = qs.filter(result_item__local_demand_index__gte=0.5,
                       result_item__local_demand_index__lt=0.8)
    elif f_local_demand == '≤ 0,5 (значительно хуже)':
        qs = qs.filter(result_item__local_demand_index__lt=0.5)

    # Manual correction = the final matrix decision differs from the algorithm's
    # automatic selection (selected != auto_selected on the result item).
    f_correction = request.GET.get('f_correction', '').strip()
    if f_correction in ('yes', 'no'):
        differs = Q(result_item__selected=True, result_item__auto_selected=False) | \
                  Q(result_item__selected=False, result_item__auto_selected=True)
        if f_correction == 'yes':
            qs = qs.filter(differs)
        else:
            qs = qs.exclude(differs)

    # Sort — SQL column names for raw query (used below in raw SQL)
    sort_map_sql = {
        'exchange_code': 'sku.exchange_code', 'article': 'sku.article', 'name': 'sku.name',
        'uom': 'sku.unit_of_measure', 'bl': 'bl.name', 'pg': 'pg.name',
        'series': 'sku.series', 'size': 'sku.size', 'colour': 'sku.colour',
        'core_significance': 'ari.core_significance',
        'core_significance_base': 'ari.core_significance_base',
        'local_demand_index': 'ari.local_demand_index',
        'surface': 'sku.surface_type', 'segment': 'sku.price_segment',
        'shipping_place': 'sku.shipping_place',
        'is_new': 'std.is_new', 'abc_div': 'std.abc_div', 'demand_type': 'std.demand_type',
        'adi': 'std.adi', 'cv2': 'std.cv2', 'model': 'std.forecast_model', 'mape': 'std.mape',
        'f1': 'std.forecast_m1', 'f2': 'std.forecast_m2', 'f3': 'std.forecast_m3',
        'avg_daily_sales': 'std.avg_daily_sales', 'avg_daily_forecast': 'std.avg_daily_forecast',
        'revenue': 'std.period_revenue', 'sales_qty': 'std.period_sales_qty',
        'rop': 'std.reorder_point', 'safety_stock': 'std.safety_stock', 'max_stock': 'std.max_stock',
        'lead_time_days': 'std.lead_time_days', 'coverage_period_days': 'std.coverage_period_days',
        'ss_method': 'std.ss_method',
        'allowed_shipment_in_boxes': 'std.allowed_shipment_in_boxes',
        'standard_package_size': 'std.standard_package_size', 'box_package_size': 'std.box_package_size',
        'selected': 'ari.selected', 'auto_selected': 'ari.auto_selected',
        'core_significance': 'ari.core_significance',
        'core_significance_base': 'ari.core_significance_base',
        'local_demand_index': 'ari.local_demand_index',
        'collection': 'sku.collection', 'collection_year': 'sku.collection_year',
        'is_active': 'sku.is_active', 'discontinued': 'sku.discontinued',
        'made_to_order': 'sku.made_to_order', 'package_type': 'sku.package_type',
        'unit_of_measure_ax': 'sku.unit_of_measure_ax',
        'demand_value': 'std.demand_value', 'demand_share': 'std.demand_share',
        'user_safety_stock': 'std.user_safety_stock', 'user_reorder_point': 'std.user_reorder_point',
        'user_max_stock': 'std.user_max_stock',
    }

    total = qs.count()

    def safe_float(val):
        try:
            return float(val) if val is not None else 0
        except (ValueError, TypeError, ArithmeticError):
            return 0

    # Use raw SQL to bypass Django's Decimal converter crash on SQLite
    from django.db import connection

    # Build WHERE clause from filters
    where_parts = ['std.task_id = %s']
    params = [task_id]

    if search:
        # exchange_code is an IntegerField: LIKE against it is an error on
        # PostgreSQL (integer ~~ unknown). CAST to text so a numeric code can be
        # searched with LIKE on both engines.
        where_parts.append(
            '(sku.name LIKE %s OR sku.article LIKE %s '
            "OR CAST(sku.exchange_code AS TEXT) LIKE %s "
            'OR sku.collection LIKE %s OR sku.series LIKE %s)'
        )
        params.extend([f'%{search}%', f'%{search}%', f'%{search}%', f'%{search}%', f'%{search}%'])

    for param_name, field in [
        ('f_bl', 'bl.name'), ('f_pg', 'pg.name'),
        ('f_segment', 'sku.price_segment'), ('f_surface', 'sku.surface_type'),
        ('f_colour', 'sku.colour'), ('f_series', 'sku.series'), ('f_size', 'sku.size'),
        ('f_article', 'sku.article'),
    ]:
        val = request.GET.get(param_name, '').strip()
        if val:
            where_parts.append(f'{field} = %s')
            params.append(val)

    f_new = request.GET.get('f_new', '')
    if f_new == 'yes':
        where_parts.append('std.is_new = TRUE')
    elif f_new == 'no':
        where_parts.append('std.is_new = FALSE')

    f_abc = request.GET.get('f_abc', '')
    if f_abc:
        where_parts.append('std.abc_div = %s')
        params.append(f_abc)

    f_demand = request.GET.get('f_demand', '')
    if f_demand:
        where_parts.append('std.demand_type = %s')
        params.append(f_demand)

    # Forecast model filter (must be applied to raw SQL so count & rows match)
    f_model = request.GET.get('f_model', '').strip()
    if f_model:
        where_parts.append('std.forecast_model = %s')
        params.append(f_model)

    # Numeric range filters for revenue & sales qty (period totals)
    for get_min, get_max, field in [
        ('f_revenue_min', 'f_revenue_max', 'std.period_revenue'),
        ('f_qty_min', 'f_qty_max', 'std.period_sales_qty'),
    ]:
        vmin = request.GET.get(get_min, '').strip()
        vmax = request.GET.get(get_max, '').strip()
        if vmin:
            where_parts.append(f'{field} >= %s')
            params.append(float(vmin))
        if vmax:
            where_parts.append(f'{field} <= %s')
            params.append(float(vmax))

    # Safety stock method filter (statistical / empirical / none)
    f_ss = request.GET.get('f_ss_method', '')
    if f_ss in ('statistical', 'empirical', 'none'):
        where_parts.append('std.ss_method = %s')
        params.append(f_ss)

    f_in_matrix = request.GET.get('f_in_matrix', '')
    if f_in_matrix == 'yes': where_parts.append('ari.selected = TRUE')
    elif f_in_matrix == 'no': where_parts.append('ari.selected = FALSE')

    f_in_matrix_orig = request.GET.get('f_in_matrix_orig', '')
    if f_in_matrix_orig == 'yes': where_parts.append('ari.auto_selected = TRUE')
    elif f_in_matrix_orig == 'no': where_parts.append('ari.auto_selected = FALSE')

    # Exclusion reason filter (mirrors ORM path above).
    f_exclusion = request.GET.get('f_exclusion', '').strip()
    if f_exclusion:
        from apps.assortment.cleaning import (
            REASON_INACTIVE, REASON_MIN, REASON_IQR, REASON_NEW, REASON_NOT_SELECTED,
        )
        reason_map = {
            'В матрице': '',
            'inactive': REASON_INACTIVE,
            'min_cut': REASON_MIN,
            'new_cut': REASON_NEW,
            'iqr_cut': REASON_IQR,
            'not_selected': REASON_NOT_SELECTED,
        }
        reason = reason_map.get(f_exclusion)
        if reason is not None:
            if reason == '':
                where_parts.append("COALESCE(ari.exclusion_reason, '') = ''")
            else:
                where_parts.append('ari.exclusion_reason = %s')
                params.append(reason)

    # --- Filters mirrored from the optimization (assortment) tab ---
    # Significance bands, matching the document table and its colours. NULL is kept
    # apart from the weak band: an unscored article is not a weak article.
    f_significance = request.GET.get('f_significance', '').strip()
    if f_significance == 'Ядро (≤50%)':
        where_parts.append('ari.core_significance IS NOT NULL AND ari.core_significance <= 50')
    elif f_significance == 'Значимая (51–70%)':
        where_parts.append('ari.core_significance > 50 AND ari.core_significance <= 70')
    elif f_significance == 'Заметная (71–85%)':
        where_parts.append('ari.core_significance > 70 AND ari.core_significance <= 85')
    elif f_significance == 'Слабая (86–95%)':
        where_parts.append('ari.core_significance > 85')
    elif f_significance == 'Без значения':
        where_parts.append('ari.core_significance IS NULL')

    # Local demand index bands, matching the document table and its colours.
    f_local_demand = request.GET.get('f_local_demand', '').strip()
    if f_local_demand == 'Нет в подразделении':
        where_parts.append('ari.local_demand_index IS NULL')
    elif f_local_demand == '≥ 1,5 (значительно лучше)':
        where_parts.append('ari.local_demand_index >= 1.5')
    elif f_local_demand == '1,2 – 1,5 (лучше)':
        where_parts.append('ari.local_demand_index >= 1.2 AND ari.local_demand_index < 1.5')
    elif f_local_demand == '0,8 – 1,2 (близко к группе)':
        where_parts.append('ari.local_demand_index >= 0.8 AND ari.local_demand_index < 1.2')
    elif f_local_demand == '0,5 – 0,8 (хуже)':
        where_parts.append('ari.local_demand_index >= 0.5 AND ari.local_demand_index < 0.8')
    elif f_local_demand == '≤ 0,5 (значительно хуже)':
        where_parts.append('ari.local_demand_index < 0.5')

    # --- Filters mirrored from the optimization (assortment) tab ---
    f_active = request.GET.get('f_active', '').strip()
    if f_active == 'yes': where_parts.append('sku.is_active = TRUE')
    elif f_active == 'no': where_parts.append('sku.is_active = FALSE')

    f_flagship = request.GET.get('f_flagship', '').strip()
    if f_flagship == 'yes': where_parts.append('sku.flagship_collection = 1')
    elif f_flagship == 'no': where_parts.append('sku.flagship_collection = 0')

    f_collection = request.GET.get('f_collection', '').strip()
    if f_collection:
        where_parts.append('sku.collection = %s')
        params.append(f_collection)

    # Additional SKU / standard attribute filters (mirror of ORM filters)
    f_is_active = request.GET.get('f_is_active', '').strip()
    if f_is_active == 'yes': where_parts.append('sku.is_active = TRUE')
    elif f_is_active == 'no': where_parts.append('sku.is_active = FALSE')
    f_discontinued = request.GET.get('f_discontinued', '').strip()
    if f_discontinued == 'yes': where_parts.append('sku.discontinued = TRUE')
    elif f_discontinued == 'no': where_parts.append('sku.discontinued = FALSE')
    f_made_to_order = request.GET.get('f_made_to_order', '').strip()
    if f_made_to_order == 'yes': where_parts.append('sku.made_to_order = TRUE')
    elif f_made_to_order == 'no': where_parts.append('sku.made_to_order = FALSE')
    f_collection_year = request.GET.get('f_collection_year', '').strip()
    if f_collection_year:
        where_parts.append('sku.collection_year = %s')
        params.append(f_collection_year)
    f_package_type = request.GET.get('f_package_type', '').strip()
    if f_package_type:
        where_parts.append('sku.package_type = %s')
        params.append(f_package_type)
    f_unit_of_measure_ax = request.GET.get('f_unit_of_measure_ax', '').strip()
    if f_unit_of_measure_ax:
        where_parts.append('sku.unit_of_measure_ax = %s')
        params.append(f_unit_of_measure_ax)
    for get_min, get_max, field in [
        ('f_demand_value_min', 'f_demand_value_max', 'std.demand_value'),
        ('f_demand_share_min', 'f_demand_share_max', 'std.demand_share'),
        ('f_user_safety_stock_min', 'f_user_safety_stock_max', 'std.user_safety_stock'),
        ('f_user_reorder_point_min', 'f_user_reorder_point_max', 'std.user_reorder_point'),
        ('f_user_max_stock_min', 'f_user_max_stock_max', 'std.user_max_stock'),
        ('f_collection_year_min', 'f_collection_year_max', 'sku.collection_year'),
    ]:
        vmin = request.GET.get(get_min, '').strip()
        vmax = request.GET.get(get_max, '').strip()
        if vmin:
            where_parts.append(f'{field} >= %s'); params.append(float(vmin))
        if vmax:
            where_parts.append(f'{field} <= %s'); params.append(float(vmax))

    if f_correction == 'yes': where_parts.append('ari.selected != ari.auto_selected')
    elif f_correction == 'no': where_parts.append('ari.selected = ari.auto_selected')

    where_sql = ' AND '.join(where_parts)

    # Total must reflect the same filters as the row query (raw SQL), so
    # pagination is correct when filters are active.
    count_sql = f"""SELECT COUNT(*) FROM storage_standards_assortmentstandard std
        JOIN assortment_assortmentresultitem ari ON ari.id = std.result_item_id
        JOIN nomenclature_sku sku ON std.sku_id = sku.id
        LEFT JOIN nomenclature_businessline bl ON sku.business_line_id = bl.id
        LEFT JOIN nomenclature_productgroup pg ON sku.product_group_id = pg.id
        WHERE {where_sql}"""
    with connection.cursor() as _cur:
        _cur.execute(count_sql, params)
        total = _cur.fetchone()[0]

    # Matrix counters over the current (filtered) selection:
    # auto_selected = in matrix by original/automatic calc; selected = in matrix after corrections.
    matrix_sql = f"""SELECT
                COALESCE(SUM(CASE WHEN ari.auto_selected THEN 1 ELSE 0 END), 0),
                COALESCE(SUM(CASE WHEN ari.selected THEN 1 ELSE 0 END), 0)
            FROM storage_standards_assortmentstandard std
            JOIN assortment_assortmentresultitem ari ON ari.id = std.result_item_id
            JOIN nomenclature_sku sku ON std.sku_id = sku.id
            LEFT JOIN nomenclature_businessline bl ON sku.business_line_id = bl.id
            LEFT JOIN nomenclature_productgroup pg ON sku.product_group_id = pg.id
            WHERE {where_sql}"""
    with connection.cursor() as _cur:
        _cur.execute(matrix_sql, params)
        auto_sel, sel = _cur.fetchone()

    # Build ORDER BY
    order_sql = f'{"-" if order == "desc" else ""}{sort_map_sql.get(sort, "sku.exchange_code")}'
    order_sql = order_sql.replace('-', '') + (' DESC' if order == 'desc' else '')
    # PostgreSQL puts NULLs FIRST on DESC and LAST on ASC by default, so sorting a
    # column that has gaps opens the view on empty rows when descending. For
    # significance that reads as "the weakest articles are 40%" - the opposite of the
    # truth. Pin the unscored rows to the end in both directions.
    if sort in ('core_significance', 'core_significance_base', 'local_demand_index'):
        order_sql += ' NULLS LAST'

    sql = f"""
        SELECT sku.id, sku.id AS sku_id, sku.exchange_code, sku.article, sku.name,
               sku.unit_of_measure, bl.name as bl_name, pg.name as pg_name,
               sku.series, sku.size, sku.colour, sku.surface_type, sku.price_segment,
               sku.shipping_place, sku.collection, sku.collection_year,
               sku.is_active, sku.discontinued, sku.made_to_order,
               sku.package_type, sku.unit_of_measure_ax,
               std.is_new, std.abc_div, std.demand_type, std.adi, std.cv2,
               std.forecast_model, std.mape,
               std.forecast_m1, std.forecast_m2, std.forecast_m3,
               std.demand_value, std.demand_share,
               std.safety_stock, std.reorder_point, std.max_stock,
               std.user_safety_stock, std.user_reorder_point, std.user_max_stock,
               std.avg_daily_sales, std.avg_daily_forecast,
               std.period_sales_qty, std.period_revenue,
               std.lead_time_days, std.coverage_period_days, std.ss_method,
               std.allowed_shipment_in_boxes, std.standard_package_size, std.box_package_size,
               ari.selected, ari.auto_selected,
               ari.exclusion_reason,
               ari.core_significance, ari.core_significance_base,
               ari.local_demand_index
        FROM storage_standards_assortmentstandard std
        JOIN assortment_assortmentresultitem ari ON ari.id = std.result_item_id
        JOIN nomenclature_sku sku ON std.sku_id = sku.id
        LEFT JOIN nomenclature_businessline bl ON sku.business_line_id = bl.id
        LEFT JOIN nomenclature_productgroup pg ON sku.product_group_id = pg.id
        WHERE {where_sql}
        ORDER BY {order_sql}
        LIMIT %s OFFSET %s
    """
    params.extend([page_size, offset])

    rows = []
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        columns = [col[0] for col in cursor.description]
        for row in cursor.fetchall():
            row_dict = dict(zip(columns, row))
            rows.append({
                'id': row_dict['id'], 'sku_id': row_dict['sku_id'], 'code': row_dict['exchange_code'],
                'article': row_dict['article'], 'name': row_dict['name'],
                'uom': row_dict['unit_of_measure'],
                'bl': row_dict['bl_name'] or '',
                'pg': row_dict['pg_name'] or '',
                'series': row_dict['series'], 'size': row_dict['size'],
                'colour': row_dict['colour'], 'surface': row_dict['surface_type'],
                'segment': row_dict['price_segment'],
                'shipping_place': row_dict['shipping_place'] or '',
                'collection': row_dict['collection'] or '',
                'collection_year': row_dict['collection_year'],
                'is_active': bool(row_dict['is_active']),
                'discontinued': bool(row_dict['discontinued']),
                'made_to_order': bool(row_dict['made_to_order']),
                'package_type': row_dict['package_type'] or '',
                'unit_of_measure_ax': row_dict['unit_of_measure_ax'] or '',
                'is_new': bool(row_dict['is_new']), 'abc_div': row_dict['abc_div'],
                'demand_type': row_dict['demand_type'],
                'demand_value': safe_float(row_dict['demand_value']),
                'demand_share': safe_float(row_dict['demand_share']),
                'adi': safe_float(row_dict['adi']), 'cv2': safe_float(row_dict['cv2']),
                'model': row_dict['forecast_model'], 'mape': safe_float(row_dict['mape']),
                'f1': safe_float(row_dict['forecast_m1']),
                'f2': safe_float(row_dict['forecast_m2']),
                'f3': safe_float(row_dict['forecast_m3']),
                'rop': safe_float(row_dict['reorder_point']),
                'safety_stock': safe_float(row_dict['safety_stock']),
                'max_stock': safe_float(row_dict['max_stock']),
                'user_safety_stock': safe_float(row_dict['user_safety_stock']),
                'user_reorder_point': safe_float(row_dict['user_reorder_point']),
                'user_max_stock': safe_float(row_dict['user_max_stock']),
                'avg_daily_sales': safe_float(row_dict['avg_daily_sales']),
                'avg_daily_forecast': safe_float(row_dict['avg_daily_forecast']),
                'sales_qty': safe_float(row_dict['period_sales_qty']),
                'revenue': safe_float(row_dict['period_revenue']),
                'ss_method': row_dict['ss_method'] or 'none',
                'lead_time_days': row_dict['lead_time_days'] or 21,
                'coverage_period_days': row_dict['coverage_period_days'] or 45,
                'allowed_shipment_in_boxes': bool(row_dict['allowed_shipment_in_boxes']),
                'standard_package_size': safe_float(row_dict['standard_package_size']),
                'box_package_size': safe_float(row_dict['box_package_size']),
                'selected': bool(row_dict['selected']),
                'auto_selected': bool(row_dict['auto_selected']),
                # Причина исключения из матрицы (пусто, если SKU в матрице).
                'exclusion_reason': row_dict.get('exclusion_reason') or '',
                # Core significance from the optimization run. NULL means the sweep
                # never placed the article - a dash, not a weak one.
                'core_significance': row_dict.get('core_significance'),
                'core_significance_base': row_dict.get('core_significance_base'),
                'local_demand_index': row_dict.get('local_demand_index'),
                'saved': True,
            })

    return JsonResponse({
        'total': total, 'page': page, 'page_size': page_size,
        'pages': (total + page_size - 1) // page_size, 'rows': rows, 'saved': True,
        'counts': {'auto_selected': int(auto_sel), 'selected': int(sel), 'grand': total},
        'pin_sku': pin_sku if pin_sku else None, 'pin_page': page if pin_sku else None,
    })


def standards_sales_forecast_api(request, task_id):
    """API: monthly sales + 3-month forecast for a specific SKU."""
    from apps.assortment.models import AssortmentTask
    from apps.sales.models import SalesHistory
    from apps.nomenclature.models import SKU
    from django.db.models import Sum
    from django.db.models.functions import TruncMonth
    from datetime import datetime as dt

    task = get_object_or_404(AssortmentTask, pk=task_id)
    if not _owns_task(request.user, task):
        return _forbidden(task_id)
    sku_id = request.GET.get('sku_id')

    if not sku_id:
        return JsonResponse({'error': 'sku_id required'}, status=400)

    try:
        sku = SKU.objects.get(id=sku_id)
    except SKU.DoesNotExist:
        return JsonResponse({'error': 'SKU not found'}, status=404)

    params = task.params or {}
    date_from = params.get('date_from')
    date_to = params.get('date_to')

    # Same contour as the norms calculation: head division when the task
    # says so, otherwise the physical division only.
    _use_head = bool(params.get('use_head_division', True))

    # Query sales for this SKU
    if _use_head:
        sales = SalesHistory.objects.filter(
            warehouse__head_division=task.division,
            sku__exchange_code=sku.exchange_code,
        )
    else:
        sales = SalesHistory.objects.filter(
            warehouse__division=task.division,
            sku__exchange_code=sku.exchange_code,
        )
    if date_from:
        sales = sales.filter(date__gte=date_from)
    if date_to:
        sales = sales.filter(date__lte=date_to)

    # Filter by selected channels (same as optimization)
    channels = params.get('channels')
    if channels:
        sales = sales.filter(channel__in=channels)

    # Aggregate by month AND physical division (the chart stacks them with
    # different colours; together they are the head contour sales).
    monthly = sales.annotate(
        month=TruncMonth('date')
    ).values('month', 'warehouse__division').annotate(
        total=Sum('quantity')
    ).order_by('month', 'warehouse__division')

    # Stable division order: the task division first, then alphabetical.
    _divs_seen = []
    for row in monthly:
        _d = row['warehouse__division'] or task.division
        if _d not in _divs_seen:
            _divs_seen.append(_d)
    divisions = sorted(_divs_seen, key=lambda d: (d != task.division, d))

    sales_by_division_month = {d: {} for d in divisions}
    sales_by_month = {}
    for row in monthly:
        key = row['month'].strftime('%Y-%m')
        dv = row['warehouse__division'] or task.division
        q = float(row['total'] or 0)
        sales_by_division_month[dv][key] = q
        sales_by_month[key] = sales_by_month.get(key, 0.0) + q

    # Per-month order statistics: number of distinct orders and the largest
    # single-order quantity (max volume moved by one order for this SKU/month).
    order_stats = sales.annotate(
        month=TruncMonth('date')
    ).values('month', 'order_number').annotate(
        oqty=Sum('quantity')
    )
    orders_by_month = {}
    max_order_by_month = {}
    for row in order_stats:
        key = row['month'].strftime('%Y-%m')
        # each (month, order_number) group is one order placed that month
        orders_by_month[key] = orders_by_month.get(key, 0) + 1
        q = float(row['oqty'] or 0)
        if q > max_order_by_month.get(key, 0):
            max_order_by_month[key] = q

    # Generate all months in period
    all_months = []
    if date_from and date_to:
        start = dt.strptime(date_from, '%Y-%m-%d').date() if isinstance(date_from, str) else date_from
        end = dt.strptime(date_to, '%Y-%m-%d').date() if isinstance(date_to, str) else date_to
        current = start.replace(day=1)
        end_month = end.replace(day=1)
        while current <= end_month:
            all_months.append(current.strftime('%Y-%m'))
            if current.month == 12:
                current = current.replace(year=current.year + 1, month=1)
            else:
                current = current.replace(month=current.month + 1)

    # Get forecast from AssortmentStandard
    f1, f2, f3 = 0, 0, 0
    try:
        std = AssortmentStandard.objects.get(task=task, sku=sku)
        f1 = float(std.forecast_m1 or 0)
        f2 = float(std.forecast_m2 or 0)
        f3 = float(std.forecast_m3 or 0)
    except AssortmentStandard.DoesNotExist:
        pass

    # Build response: sales months + 3 forecast months
    months = all_months.copy()
    values = [sales_by_month.get(m, 0) for m in all_months]
    # Per-division monthly series aligned to `months` (same order as values).
    # Forecast months are appended later and stay zero in every division:
    # the forecast is a single contour-level figure, drawn separately.
    by_division = {
        d: [float(sales_by_division_month.get(d, {}).get(m, 0) or 0) for m in all_months]
        for d in divisions
    }
    is_forecast = [False] * len(all_months)

    # Add forecast months
    if all_months:
        last = all_months[-1]
        last_dt = dt.strptime(last + '-01', '%Y-%m-%d').date()
        for i, fv in enumerate([f1, f2, f3], 1):
            if last_dt.month + i > 12:
                fm = last_dt.replace(year=last_dt.year + 1, month=last_dt.month + i - 12, day=1)
            else:
                fm = last_dt.replace(month=last_dt.month + i, day=1)
            months.append(fm.strftime('%Y-%m'))
            values.append(fv)
            for _dv in by_division.values():
                _dv.append(0)
            is_forecast.append(True)

    return JsonResponse({
        'sku_id': sku.id,
        'uom': sku.unit_of_measure or '',
        'months': months,
        'values': values,
        'by_division': by_division,
        'divisions': divisions,
        'orders': [int(orders_by_month.get(m, 0)) for m in months],
        'max_orders': [float(max_order_by_month.get(m, 0)) for m in months],
        'is_forecast': is_forecast,
    })


def standards_filter_options_api(request, task_id):
    """API: returns unique values for each filter field in standards."""
    from apps.assortment.models import AssortmentTask

    task = get_object_or_404(AssortmentTask, pk=task_id)
    if not _owns_task(request.user, task):
        return _forbidden(task_id)
    items = AssortmentStandard.objects.filter(task=task).select_related('sku', 'sku__business_line', 'sku__product_group')

    bl_set = set()
    pg_set = set()
    uom_set = set()
    segment_set = set()
    surface_set = set()
    colour_set = set()
    model_set = set()
    shipping_set = set()
    collection_set = set()
    collection_year_set = set()
    package_type_set = set()
    unit_of_measure_ax_set = set()

    for item in items:
        s = item.sku
        if s.business_line:
            bl_set.add(str(s.business_line))
        if s.product_group:
            pg_set.add(str(s.product_group))
        if s.unit_of_measure:
            uom_set.add(s.unit_of_measure)
        if s.price_segment:
            segment_set.add(s.price_segment)
        if s.surface_type:
            surface_set.add(s.surface_type)
        if s.colour:
            colour_set.add(s.colour)
        if s.collection:
            collection_set.add(s.collection)
        if s.collection_year:
            collection_year_set.add(s.collection_year)
        if s.package_type:
            package_type_set.add(s.package_type)
        if s.unit_of_measure_ax:
            unit_of_measure_ax_set.add(s.unit_of_measure_ax)
        if item.forecast_model:
            model_set.add(item.forecast_model)
        if s.shipping_place:
            shipping_set.add(s.shipping_place)

    return JsonResponse({
        'bl': sorted(bl_set),
        'pg': sorted(pg_set),
        'uom': sorted(uom_set),
        'segment': sorted(segment_set),
        'surface': sorted(surface_set),
        'colour': sorted(colour_set),
        'collection': sorted(collection_set),
        'collection_year': sorted(collection_year_set),
        'package_type': sorted(package_type_set),
        'unit_of_measure_ax': sorted(unit_of_measure_ax_set),
        'model': sorted(model_set),
        'shipping_place': sorted(shipping_set),
    })


@login_required
def storage_standards_settings_api(request, task_id=None):
    """GET: load per-user settings (task-specific, fallback to global). POST: save."""
    user = request.user
    task = None
    if task_id:
        from apps.assortment.models import AssortmentTask
        task = AssortmentTask.objects.filter(pk=task_id).first()

    def payload(obj):
        if not obj:
            return JsonResponse({'ok': True, 'settings': None})
        return JsonResponse({
            'ok': True,
            'settings': {
                'column_order': obj.column_order or [],
                'visible_columns': obj.visible_columns or [],
                'model_mape_columns': obj.model_mape_columns or [],
                'model_mape_col_order': obj.model_mape_col_order or [],
                'model_mape_col_widths': obj.model_mape_col_widths or {},
                'column_widths': obj.column_widths or {},
                'active_filters': obj.active_filters or [],
                'filter_values': obj.filter_values or {},
            },
        })

    if request.method == 'GET':
        # Task-specific first, then global fallback
        if task:
            obj = StorageStandardUserSettings.objects.filter(user=user, task=task).first()
            if obj:
                return payload(obj)
        obj = StorageStandardUserSettings.objects.filter(user=user, task__isnull=True).first()
        return payload(obj)

    if request.method == 'POST':
        import json
        try:
            data = json.loads(request.body or '{}')
        except (ValueError, TypeError):
            return JsonResponse({'ok': False, 'error': 'bad json'}, status=400)
        obj, _ = StorageStandardUserSettings.objects.get_or_create(user=user, task=task)
        obj.column_order = data.get('column_order', obj.column_order)
        obj.visible_columns = data.get('visible_columns', obj.visible_columns)
        obj.model_mape_columns = data.get('model_mape_columns', obj.model_mape_columns)
        obj.model_mape_col_order = data.get('model_mape_col_order', obj.model_mape_col_order)
        obj.model_mape_col_widths = data.get('model_mape_col_widths', obj.model_mape_col_widths)
        obj.column_widths = data.get('column_widths', obj.column_widths)
        obj.active_filters = data.get('active_filters', obj.active_filters)
        obj.filter_values = data.get('filter_values', obj.filter_values)
        obj.save()
        return JsonResponse({'ok': True, 'settings': {
            'column_order': obj.column_order,
            'visible_columns': obj.visible_columns,
            'model_mape_columns': obj.model_mape_columns,
            'model_mape_col_order': obj.model_mape_col_order,
            'model_mape_col_widths': obj.model_mape_col_widths,
            'column_widths': obj.column_widths,
            'active_filters': obj.active_filters,
            'filter_values': obj.filter_values,
        }})

    return JsonResponse({'ok': False, 'error': 'method not allowed'}, status=405)
