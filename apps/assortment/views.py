from django.views.decorators.csrf import ensure_csrf_cookie
from django.shortcuts import render, get_object_or_404, redirect
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.http import JsonResponse
from django.db.models import Q, F
from django.db import transaction
import json
from .models import AssortmentTask
from .models import AssortmentResultItem
from .models import AssortmentUserSettings
from .cleaning import (
    REASON_INACTIVE, REASON_MIN, REASON_IQR, REASON_NEW, REASON_NOT_SELECTED,
)
from apps.storage_standards.models import AssortmentStandard
from .tasks import run_assortment_optimization_task
from apps.core import access


def _safe_float(val, default=0.0):
    """Parse a float from request data; return default on empty/garbage input."""
    try:
        return float(val)
    except (TypeError, ValueError):
        return default

def _can_delete(user, task):
    """Deleting a task follows the same division scoping as viewing it."""
    return access.can_access_task(user, task)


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
    # Only tasks of the user's granted divisions are listed, so a scoped user
    # cannot even see that other divisions exist.
    tasks = access.filter_tasks(
        request.user, AssortmentTask.objects.select_related('warehouse', 'created_by').all())
    deletable_ids = [t.id for t in tasks if _can_delete(request.user, t)]
    return render(request, 'assortment/task_list.html', {
        'tasks': tasks, 'deletable_ids': deletable_ids,
    })


@login_required
@ensure_csrf_cookie
def task_detail(request, pk):
    task = get_object_or_404(AssortmentTask, pk=pk)
    if not _owns_task(request.user, task):
        return _forbidden(pk)
    return render(request, 'assortment/task_detail.html', {
        'task': task,
        'can_delete': _can_delete(request.user, task),
    })


def task_detail_api(request, pk):
    task = get_object_or_404(AssortmentTask, pk=pk)
    if not _owns_task(request.user, task):
        return _forbidden(pk)
    try:
        page = int(request.GET.get('page', 1))
        page_size = int(request.GET.get('page_size', 100))
    except (ValueError, TypeError):
        return JsonResponse({'error': 'bad pagination params'}, status=400)
    page_size = max(1, min(page_size, 500))
    sort = request.GET.get('sort', 'abc_div')
    order = request.GET.get('order', 'asc')
    if order not in ('asc', 'desc'):
        order = 'asc'
    search = request.GET.get('search', '').strip()
    filter_selected = request.GET.get('selected', '')
    offset = (page - 1) * page_size

    r = task.result or {}
    abc_div_map = r.get('abc_div', {})
    abc_comp_map = r.get('abc_comp', {})
    order_counts = r.get('order_counts', {})
    client_counts = r.get('client_counts', {})
    new_products = set(r.get('new_products', []))
    selected_set = set(r.get('selected_skus', []))

    items = AssortmentStandard.objects.filter(task=task).select_related(
        'sku', 'sku__business_line', 'sku__product_group', 'result_item'
    ).values(
        'is_new',
        'sku__id', 'sku__exchange_code', 'sku__article', 'sku__name',
        'sku__is_active', 'sku__unit_of_measure', 'sku__series',
        'sku__collection', 'sku__size', 'sku__colour', 'sku__surface_type',
        'sku__price_segment', 'sku__flagship_collection',
        'sku__allowed_shipment_in_boxes', 'sku__standard_package_size',
        'sku__box_package_size', 'sku__collection_year', 'sku__discontinued',
        'sku__made_to_order', 'sku__package_type', 'sku__unit_of_measure_ax',
        'sku__business_line__name', 'sku__product_group__name',
        'result_item__comment', 'result_item__selected', 'result_item__exclusion_reason',
        'result_item__auto_selected', 'result_item__core_significance',
        'result_item__core_significance_base', 'result_item__local_demand_index',
        'result_item__demand_value',
    )

    if search:
        items = items.filter(
            Q(sku__name__icontains=search) |
            Q(sku__article__icontains=search) |
            Q(sku__exchange_code__icontains=search) |
            Q(sku__series__icontains=search) |
            Q(sku__collection__icontains=search)
        )
    if filter_selected == 'yes':
        items = items.filter(result_item__selected=True)
    elif filter_selected == 'no':
        items = items.filter(result_item__selected=False)

    # Correction filter (manually changed = selected differs from auto_selected)
    filter_correction = request.GET.get('correction', '') or request.GET.get('f_correction', '')
    if filter_correction == 'yes':
        items = items.exclude(result_item__selected=F('result_item__auto_selected'))
    elif filter_correction == 'no':
        items = items.filter(result_item__selected=F('result_item__auto_selected'))

    # Dynamic filters also check f_selected
    f_selected = request.GET.get('f_selected', '')
    if f_selected == 'yes':
        items = items.filter(result_item__selected=True)
    elif f_selected == 'no':
        items = items.filter(result_item__selected=False)

    # Exclusion reason filter: articles NOT in the matrix, grouped by why they were
    # cut. 'В матрице' = selected; the named reasons are the cut categories.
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
            items = items.filter(result_item__exclusion_reason=reason)

    # Server-side text/select filters
    for param, field in [
        ('f_article', 'sku__article'), ('f_series', 'sku__series'),
        ('f_collection', 'sku__collection'),
        ('f_collection_year', 'sku__collection_year'),
        ('f_size', 'sku__size'), ('f_colour', 'sku__colour'),
        ('f_surface', 'sku__surface_type'), ('f_segment', 'sku__price_segment'),
        ('f_package_type', 'sku__package_type'),
        ('f_unit_of_measure_ax', 'sku__unit_of_measure_ax'),
        ('f_bl', 'sku__business_line__name'), ('f_pg', 'sku__product_group__name'),
    ]:
        val = request.GET.get(param, '').strip()
        if val:
            items = items.filter(**{field: val})

    # Pre-fetch all items to compute sort in Python (for computed fields)
    all_items = list(items)

    # Apply computed filters (ABC, new, active, flagship) after fetching
    f_abc = request.GET.get('f_abc', '').strip()
    f_new = request.GET.get('f_new', '').strip()
    f_active = request.GET.get('f_active', '').strip()
    f_flagship = request.GET.get('f_flagship', '').strip()

    def build_row(item):
        sid = str(item['sku__id'])
        is_new = item['is_new']
        return {
            'id': item['sku__id'],
            'code': item['sku__exchange_code'],
            'article': item['sku__article'],
            'name': item['sku__name'],
            'active_article': item['sku__is_active'],
            'uom': item['sku__unit_of_measure'],
            'division': task.division,
            'bl': item['sku__business_line__name'] or '',
            'pg': item['sku__product_group__name'] or '',
            'series': item['sku__series'],
            'collection': item['sku__collection'],
            'size': item['sku__size'],
            'colour': item['sku__colour'],
            'surface': item['sku__surface_type'],
            'segment': item['sku__price_segment'],
            'is_new': is_new,
            'flagship': item['sku__flagship_collection'],
            'allowed_shipment_in_boxes': item['sku__allowed_shipment_in_boxes'],
            'standard_package_size': float(item['sku__standard_package_size'] or 0),
            'box_package_size': float(item['sku__box_package_size'] or 0),
            'collection_year': item['sku__collection_year'],
            'discontinued': bool(item['sku__discontinued']),
            'made_to_order': bool(item['sku__made_to_order']),
            'package_type': item['sku__package_type'] or '',
            'unit_of_measure_ax': item['sku__unit_of_measure_ax'] or '',
            'abc_div': abc_div_map.get(sid, '-'),
            'abc_comp': abc_comp_map.get(sid, '-'),
            'orders': order_counts.get(sid, 0),
            'clients': client_counts.get(sid, 0),
            'comment': item['result_item__comment'] or '',
            'selected': bool(item['result_item__selected']),
            'auto_selected': bool(item['result_item__auto_selected']),
            'exclusion_reason': item['result_item__exclusion_reason'] or '',
            # Core significance: the lowest matrix target at which the article enters.
            # Null means the parallel sweep has not been run for this document - which
            # is not the same as "unimportant", so the UI must not colour it.
            'core_significance': item['result_item__core_significance'],
            'core_significance_base': item['result_item__core_significance_base'],
            # Local demand index: division sales vs group sales within the same
            # (series, group, size) combination. Null means either no sales in
            # the division (bad indicator) or no sales in the group at all.
            'local_demand_index': item['result_item__local_demand_index'],
            # demand_value is needed by the local_demand_index filter to
            # distinguish "no sales in division" (bad indicator) from
            # "no sales in group at all" (nothing to compare).
            'demand_value': (item['result_item__demand_value']
                             if item['result_item__demand_value'] is not None else 0),
        }

    rows = [build_row(item) for item in all_items]

    # Apply computed filters
    if f_abc:
        rows = [r for r in rows if r['abc_div'] == f_abc]
    if f_new == 'yes':
        rows = [r for r in rows if r['is_new']]
    elif f_new == 'no':
        rows = [r for r in rows if not r['is_new']]
    if f_active == 'yes':
        rows = [r for r in rows if r['active_article']]
    elif f_active == 'no':
        rows = [r for r in rows if not r['active_article']]
    if f_flagship == 'yes':
        rows = [r for r in rows if r['flagship']]
    elif f_flagship == 'no':
        rows = [r for r in rows if not r['flagship']]
    f_discontinued = request.GET.get('f_discontinued', '').strip()
    if f_discontinued == 'yes':
        rows = [r for r in rows if r['discontinued']]
    elif f_discontinued == 'no':
        rows = [r for r in rows if not r['discontinued']]
    f_made_to_order = request.GET.get('f_made_to_order', '').strip()
    if f_made_to_order == 'yes':
        rows = [r for r in rows if r['made_to_order']]
    elif f_made_to_order == 'no':
        rows = [r for r in rows if not r['made_to_order']]
    f_collection = request.GET.get('f_collection', '').strip()
    if f_collection:
        rows = [r for r in rows if (r['collection'] or '') == f_collection]

    # Significance bands, matching the colours in the column. Applied after the rows
    # are built because the band is derived from the threshold. 'Без значения' is a
    # real choice: an article the sweep never placed is not a weak article, it is an
    # unmeasured one, and lumping it in with 86-95% would misreport it.
    f_significance = request.GET.get('f_significance', '').strip()
    if f_significance:
        bands = {
            'Ядро (≤50%)':        lambda r: r['core_significance'] is not None and r['core_significance'] <= 50,
            'Значимая (51–70%)':  lambda r: r['core_significance'] is not None and 50 < r['core_significance'] <= 70,
            'Заметная (71–85%)':  lambda r: r['core_significance'] is not None and 70 < r['core_significance'] <= 85,
            'Слабая (86–95%)':    lambda r: r['core_significance'] is not None and r['core_significance'] > 85,
            'Без значения':       lambda r: r['core_significance'] is None,
        }
        test = bands.get(f_significance)
        if test:
            rows = [r for r in rows if test(r)]

    # Local demand index bands, matching the colours in the column.
    # 'Нет в подразделении' means the SKU has no sales in the division but has
    # sales in the group — a bad indicator, shown as a dash with dark-red.
    f_local_demand = request.GET.get('f_local_demand', '').strip()
    if f_local_demand:
        def _ldi_val(r):
            v = r.get('local_demand_index')
            if v is None:
                return None
            try:
                return float(v)
            except (TypeError, ValueError):
                return None
        ldi_bands = {
            'Нет в подразделении': lambda r: _ldi_val(r) is None and (r.get('demand_value') or 0) > 0,
            '≥ 1,5 (значительно лучше)': lambda r: _ldi_val(r) is not None and _ldi_val(r) >= 1.5,
            '1,2 – 1,5 (лучше)':        lambda r: _ldi_val(r) is not None and 1.2 <= _ldi_val(r) < 1.5,
            '0,8 – 1,2 (близко к группе)': lambda r: _ldi_val(r) is not None and 0.8 <= _ldi_val(r) < 1.2,
            '0,5 – 0,8 (хуже)':          lambda r: _ldi_val(r) is not None and 0.5 <= _ldi_val(r) < 0.8,
            '≤ 0,5 (значительно хуже)':  lambda r: _ldi_val(r) is not None and _ldi_val(r) < 0.5,
        }
        ldi_test = ldi_bands.get(f_local_demand)
        if ldi_test:
            rows = [r for r in rows if ldi_test(r)]

    # Sort
    sort_dirs = {
        'exchange_code': lambda r: r['code'], 'article': lambda r: r['article'],
        'name': lambda r: r['name'], 'active_article': lambda r: r['active_article'],
        'uom': lambda r: r['uom'], 'division': lambda r: r['division'],
        'bl': lambda r: r['bl'], 'pg': lambda r: r['pg'],
        'series': lambda r: r['series'], 'size': lambda r: r['size'],
        'colour': lambda r: r['colour'], 'surface': lambda r: r['surface'],
        'segment': lambda r: r['segment'], 'is_new': lambda r: r['is_new'],
        'flagship': lambda r: r['flagship'], 'collection': lambda r: r['collection'] or '',
        'collection_year': lambda r: r['collection_year'] or 0,
        'discontinued': lambda r: r['discontinued'],
        'made_to_order': lambda r: r['made_to_order'],
        'package_type': lambda r: r['package_type'] or '',
        'unit_of_measure_ax': lambda r: r['unit_of_measure_ax'] or '',
        'abc_div': lambda r: r['abc_div'], 'abc_comp': lambda r: r['abc_comp'],
        'orders': lambda r: r['orders'], 'clients': lambda r: r['clients'],
        'selected': lambda r: r['selected'],
        # Significance sorts so that "not scored yet" lands at the bottom in BOTH
        # directions instead of interleaving with real values: null carries no rank,
        # so a reader sorting by core sees the core first and the missing data last.
        #
        # Ascending must therefore reverse the null marker too, otherwise `reverse`
        # pushes the nulls (0) to the top and the reader opens the core view on a
        # screen of dashes. reverse= is global, so the key itself flips sign when
        # descending: keep the "has value" flag positive and flip only the threshold
        # when the sort is descending, then restore the nulls to the bottom by
        # sorting them out of the reversed pass entirely.
        'core_significance': lambda r: (
            r['core_significance'] if r['core_significance'] is not None else 10 ** 6
        ),
        'local_demand_index': lambda r: (
            r['local_demand_index'] if r['local_demand_index'] is not None else 10 ** 6
        ),
    }
    if sort in sort_dirs:
        rows.sort(key=sort_dirs[sort], reverse=(order == 'desc'))
        if sort == 'core_significance' and order == 'desc':
            # reverse=True lifts the sentinel above every real threshold, so the
            # unscored rows would open the view. Move them back to the end.
            scored = [r for r in rows if r['core_significance'] is not None]
            unscored = [r for r in rows if r['core_significance'] is None]
            rows = scored + unscored
        if sort == 'local_demand_index' and order == 'desc':
            scored = [r for r in rows if r['local_demand_index'] is not None]
            unscored = [r for r in rows if r['local_demand_index'] is None]
            rows = scored + unscored

    total = len(rows)
    # Matrix counters over the current (filtered) selection.
    # auto_selected = in matrix by automatic calculation; selected = in matrix after corrections.
    auto_sel = sum(1 for r in rows if r['auto_selected'])
    sel = sum(1 for r in rows if r['selected'])
    page_rows = rows[offset:offset + page_size]

    return JsonResponse({
        'total': total, 'page': page, 'page_size': page_size,
        'pages': (total + page_size - 1) // page_size, 'rows': page_rows,
        'counts': {'auto_selected': auto_sel, 'selected': sel, 'grand': total},
    })


@login_required
def assortment_settings_api(request, task_id=None):
    """GET: load per-user settings (task-specific, fallback to global). POST: save."""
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
                'column_widths': obj.column_widths or {},
                'active_filters': obj.active_filters or [],
                'filter_values': obj.filter_values or {},
            },
        })

    if request.method == 'GET':
        if task:
            obj = AssortmentUserSettings.objects.filter(user=user, task=task).first()
            if obj:
                return payload(obj)
        obj = AssortmentUserSettings.objects.filter(user=user, task__isnull=True).first()
        return payload(obj)

    if request.method == 'POST':
        import json
        try:
            data = json.loads(request.body or '{}')
        except (ValueError, TypeError):
            return JsonResponse({'ok': False, 'error': 'bad json'}, status=400)
        obj, _ = AssortmentUserSettings.objects.get_or_create(user=user, task=task)
        obj.column_order = data.get('column_order', obj.column_order)
        obj.visible_columns = data.get('visible_columns', obj.visible_columns)
        obj.column_widths = data.get('column_widths', obj.column_widths)
        obj.active_filters = data.get('active_filters', obj.active_filters)
        obj.filter_values = data.get('filter_values', obj.filter_values)
        obj.save()
        return JsonResponse({'ok': True, 'settings': {
            'column_order': obj.column_order,
            'visible_columns': obj.visible_columns,
            'column_widths': obj.column_widths,
            'active_filters': obj.active_filters,
            'filter_values': obj.filter_values,
        }})

    return JsonResponse({'ok': False, 'error': 'method not allowed'}, status=405)


def task_filter_options_api(request, pk):
    """API: returns unique values for each filter field."""
    task = get_object_or_404(AssortmentTask, pk=pk)
    if not _owns_task(request.user, task):
        return _forbidden(pk)

    items = AssortmentStandard.objects.filter(task=task).select_related('sku')

    bl_set = set()
    pg_set = set()
    segment_set = set()
    surface_set = set()
    colour_set = set()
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

    return JsonResponse({
        'bl': sorted(bl_set),
        'pg': sorted(pg_set),
        'segment': sorted(segment_set),
        'surface': sorted(surface_set),
        'colour': sorted(colour_set),
        'collection': sorted(collection_set),
        'collection_year': sorted(collection_year_set),
        'package_type': sorted(package_type_set),
        'unit_of_measure_ax': sorted(unit_of_measure_ax_set),
    })


@login_required
def task_toggle_sku(request, pk):
    if request.method != 'POST':
        return JsonResponse({'error': 'POST required'}, status=405)
    task = get_object_or_404(AssortmentTask, pk=pk)
    if not _owns_task(request.user, task):
        return _forbidden(pk)
    if task.status != 'completed':
        return JsonResponse({'error': 'Not completed'}, status=400)
    item_id = request.POST.get('item_id')
    item = get_object_or_404(AssortmentStandard, id=item_id, task=task)
    # The matrix decision is owned by AssortmentResultItem (SSOT).
    result_item, _ = AssortmentResultItem.objects.get_or_create(
        task=task, sku_id=item.sku_id,
        defaults={'selected': False, 'auto_selected': False, 'comment': item.comment or ''}
    )
    result_item.selected = not result_item.selected
    result_item.save(update_fields=['selected'])
    # Keep the FK on the standards row pointed at the SSOT item.
    if item.result_item_id != result_item.id:
        item.result_item = result_item
        item.save(update_fields=['result_item'])
    return JsonResponse({'ok': True, 'selected': result_item.selected})


@login_required
def task_save_corrections(request, pk):
    """Atomically persist matrix corrections (selected) and comments for many items at once.

    Body (JSON): {"items": [{"id": <int>, "selected": <bool, optional>, "comment": <str, optional>}, ...]}
    After saving, refreshes the cached `selected_skus` list in task.result so downstream
    pages (e.g. storage standards) see the corrected selection.
    """
    task = get_object_or_404(AssortmentTask, pk=pk)
    if not _owns_task(request.user, task):
        return _forbidden(pk)
    if task.status != 'completed':
        return JsonResponse({'error': 'Not completed'}, status=400)
    if request.method != 'POST':
        return JsonResponse({'error': 'POST required'}, status=405)
    try:
        data = json.loads(request.body)
    except (ValueError, TypeError):
        return JsonResponse({'error': 'bad json'}, status=400)
    items = data.get('items') or []
    if not isinstance(items, list):
        return JsonResponse({'error': 'items must be a list'}, status=400)

    updated = 0
    for it in items:
        if not isinstance(it, dict):
            continue
        item_id = it.get('id')
        # The single source of truth for the matrix lives in AssortmentResultItem.
        try:
            result_item = AssortmentResultItem.objects.get(task=task, sku_id=item_id)
        except AssortmentResultItem.DoesNotExist:
            # Fallback: create it from the (possibly already-corrected) standard.
            try:
                std = AssortmentStandard.objects.get(task=task, sku_id=item_id)
                result_item = AssortmentResultItem.objects.create(
                    task=task, sku_id=item_id,
                    selected=bool(std.result_item.selected) if std.result_item else False,
                    auto_selected=bool(std.result_item.auto_selected) if std.result_item else False,
                    comment=std.comment or '',
                )
            except AssortmentStandard.DoesNotExist:
                continue
        fields = []
        if 'selected' in it:
            sv = bool(it['selected'])
            if result_item.selected != sv:
                result_item.selected = sv
                fields.append('selected')
        if 'comment' in it:
            cv = it.get('comment', '') or ''
            if result_item.comment != cv:
                result_item.comment = cv
                fields.append('comment')
        if fields:
            result_item.save(update_fields=fields)
            updated += 1
        # AssortmentStandard no longer stores the matrix (it references
        # result_item); nothing to mirror here — the norms recalculation reads
        # the SSOT directly.

    # Refresh cached selected_skus so downstream (norms/standards) reflect corrections
    try:
        selected_ids = list(
            AssortmentResultItem.objects.filter(task=task, selected=True).values_list('sku_id', flat=True)
        )
        r = task.result or {}
        r['selected_skus'] = selected_ids
        task.result = r
        task.save(update_fields=['result'])
    except Exception:
        pass

    return JsonResponse({'ok': True, 'updated': updated})


@login_required
def task_recalculate(request, pk):
    """Recalculate optimization with same parameters."""
    task = get_object_or_404(AssortmentTask, pk=pk)
    if not _owns_task(request.user, task):
        return _forbidden(pk)
    from apps.storage_standards.models import AssortmentStandard

    # Concurrency guard FIRST: claim the task before wiping any rows, so a
    # second concurrent request cannot delete the standards of a run that is
    # currently in progress. Same atomic compare-and-swap as the standards
    # calculation endpoint.
    claimed = AssortmentTask.objects.filter(
        pk=pk, status__in=['pending', 'failed', 'completed']
    ).update(status='running')
    if not claimed:
        messages.error(request, 'Оптимизация по этой задаче уже выполняется')
        return redirect('assortment:task_detail', pk=task.pk)

    # Clear existing results (atomic: never leave the table half-wiped)
    with transaction.atomic():
        AssortmentStandard.objects.filter(task=task).delete()
        task.result = None
        task.save(update_fields=['result'])

    # Run optimization (kept outside the transaction — long synchronous work)
    from .tasks import run_assortment_optimization_task
    run_assortment_optimization_task(task.id)

    messages.success(request, 'Оптимизация пересчитана. Нормативы обнулены.')
    return redirect('assortment:task_detail', pk=task.pk)


@login_required
def task_edit(request, pk):
    """Edit task parameters and recalculate."""
    task = get_object_or_404(AssortmentTask, pk=pk)
    if not _owns_task(request.user, task):
        return _forbidden(pk)
    from apps.sales.models import SalesHistory
    from apps.storage_standards.models import AssortmentStandard
    from apps.core.views import _get_setting

    # Get all available channels
    all_channels = sorted(SalesHistory.objects.exclude(channel='').values_list('channel', flat=True).distinct())

    if request.method == 'POST':
        from apps.warehouses.models import Warehouse
        from datetime import datetime as dt

        division = request.POST.get('division')
        if not access.has_division_access(request.user, division):
            messages.error(request, 'Нет доступа к выбранному подразделению.')
            return redirect('assortment:task_edit', pk=pk)
        date_from = request.POST.get('date_from')
        date_to = request.POST.get('date_to')
        target_coverage = _safe_float(request.POST.get('target_coverage'), 95)
        criterion = request.POST.get('optimization_criterion', 'orders')
        channels = request.POST.getlist('channels')

        # Default channels from settings if none selected
        if not channels:
            channels = _get_setting('default_channels', list(all_channels))

        # Update task
        include_new = request.POST.get('include_new') == 'true'
        min_sales_count = _safe_float(request.POST.get('min_sales_count'), 1.5)
        iqr_k = _safe_float(request.POST.get('iqr_k'), 3.0)
        if 'use_head_division' in request.POST:
            use_head_division = request.POST.get('use_head_division') == 'true'
        else:
            use_head_division = bool((task.params or {}).get('use_head_division', True))
        representative_wh = Warehouse.objects.filter(division=division).first()
        task.warehouse = representative_wh
        task.division = division
        task.target_coverage = target_coverage
        task.optimization_criterion = criterion
        task.params = {'date_from': date_from, 'date_to': date_to, 'channels': channels,
                       'include_new': include_new,
                       'min_sales_count': min_sales_count, 'iqr_k': iqr_k,
                       'use_head_division': use_head_division}
        task.save()

        # Clear and recalculate (atomic delete+reset; optimization kept outside)
        with transaction.atomic():
            AssortmentStandard.objects.filter(task=task).delete()
            task.status = 'pending'
            task.result = None
            task.save()

        from .tasks import run_assortment_optimization_task
        run_assortment_optimization_task(task.id)

        messages.success(request, 'Параметры обновлены, оптимизация пересчитана')
        return redirect('assortment:task_detail', pk=task.pk)

    # GET - show edit form
    from apps.warehouses.models import Warehouse
    divisions = Warehouse.objects.filter(is_active=True).values_list('division', flat=True).distinct().order_by('division')
    selected_channels = (task.params or {}).get('channels', list(all_channels))

    return render(request, 'assortment/task_edit.html', {
        'task': task,
        'divisions': divisions,
        'all_channels': all_channels,
        'selected_channels': selected_channels,
    })


def task_update_comment(request, pk):
    if request.method != 'POST':
        return JsonResponse({'error': 'POST required'}, status=405)
    task = get_object_or_404(AssortmentTask, pk=pk)
    if not _owns_task(request.user, task):
        return _forbidden(pk)
    item_id = request.POST.get('item_id')
    comment = request.POST.get('comment', '')
    item = get_object_or_404(AssortmentStandard, id=item_id, task=task)
    item.comment = comment
    item.save(update_fields=['comment'])
    return JsonResponse({'ok': True})


@login_required
def task_delete(request, pk):
    task = get_object_or_404(AssortmentTask, pk=pk)
    if not _owns_task(request.user, task):
        return _forbidden(pk)
    if not _can_delete(request.user, task):
        messages.error(request, 'Нет прав')
        return redirect('assortment:task_list')
    if request.method == 'POST':
        with transaction.atomic():
            AssortmentStandard.objects.filter(task=task).delete()
            task.delete()
        messages.success(request, 'Удалено')
        return redirect('assortment:task_list')
    return render(request, 'assortment/task_confirm_delete.html', {'task': task})


@login_required
def run_optimization(request):
    from apps.warehouses.models import Warehouse
    from apps.sales.models import SalesHistory
    from apps.core.views import _get_setting
    from datetime import datetime

    # Get all available channels
    all_channels = sorted(SalesHistory.objects.exclude(channel='').values_list('channel', flat=True).distinct())

    if request.method == 'POST':
        division = request.POST.get('division')
        # Division-level guard, same rule as opening a document: a
        # non-admin may only create documents for divisions granted in
        # their card. Without this a user could create a document for
        # another division that then disappears from their own list.
        if not access.has_division_access(request.user, division):
            messages.error(request, 'Нет доступа к выбранному подразделению.')
            return redirect('assortment:run_optimization')
        target_coverage = _safe_float(request.POST.get('target_coverage'), 95)
        criterion = request.POST.get('optimization_criterion', 'orders')
        date_from = request.POST.get('date_from')
        date_to = request.POST.get('date_to')
        channels = request.POST.getlist('channels')

        # Default channels from settings if none selected
        if not channels:
            channels = _get_setting('default_channels', list(all_channels))

        # Parse dates
        try:
            date_from = datetime.strptime(date_from, '%Y-%m-%d').date()
            date_to = datetime.strptime(date_to, '%Y-%m-%d').date()
        except (ValueError, TypeError):
            messages.error(request, 'Некорректные даты')
            return redirect('assortment:run_optimization')

        include_new = request.POST.get('include_new') == 'true'
        min_sales_count = _safe_float(request.POST.get('min_sales_count'), 1.5)
        iqr_k = _safe_float(request.POST.get('iqr_k'), 3.0)
        if 'use_head_division' in request.POST:
            use_head_division = request.POST.get('use_head_division') == 'true'
        else:
            use_head_division = True
        representative_wh = Warehouse.objects.filter(division=division).first()
        task = AssortmentTask.objects.create(
            warehouse=representative_wh, division=division,
            created_by=request.user,
            target_coverage=target_coverage, optimization_criterion=criterion,
            params={'date_from': str(date_from), 'date_to': str(date_to), 'channels': channels,
                    'include_new': include_new,
                    'min_sales_count': min_sales_count, 'iqr_k': iqr_k,
                    'use_head_division': use_head_division},
            status='pending',
        )
        run_assortment_optimization_task(task.id)
        messages.success(request, f'Оптимизация "{division}" завершена')
        return redirect('assortment:task_detail', pk=task.pk)

    divisions = Warehouse.objects.filter(is_active=True).values_list(
        'division', flat=True).distinct().order_by('division')
    default_channels = _get_setting('default_channels', list(all_channels))

    return render(request, 'assortment/run_optimization.html', {
        'divisions': divisions,
        'all_channels': all_channels,
        'default_channels': default_channels,
    })


def task_sales_pivot_api(request, pk):
    """API: returns monthly sales pivot by channel and client."""
    task = get_object_or_404(AssortmentTask, pk=pk)
    if not _owns_task(request.user, task):
        return _forbidden(pk)
    from apps.sales.models import SalesHistory
    from django.db.models import Sum
    from django.db.models.functions import TruncMonth

    params = task.params or {}
    date_from = params.get('date_from')
    date_to = params.get('date_to')

    _use_head = bool((task.params or {}).get('use_head_division', True))
    if _use_head:
        sales = SalesHistory.objects.filter(warehouse__head_division=task.division)
    else:
        sales = SalesHistory.objects.filter(warehouse__division=task.division)
    if date_from:
        sales = sales.filter(date__gte=date_from)
    if date_to:
        sales = sales.filter(date__lte=date_to)

    # Filter by SKU if provided (use exchange_code for sales)
    sku_id = request.GET.get('sku_id')
    if sku_id:
        # Find SKU by ID and get its exchange_code
        from apps.nomenclature.models import SKU
        try:
            sku = SKU.objects.get(id=sku_id)
            # SalesHistory uses exchange_code as the SKU identifier
            sales = sales.filter(sku__exchange_code=sku.exchange_code)
        except SKU.DoesNotExist:
            pass

    # Pivot by month, channel, client
    pivot = sales.annotate(
        month=TruncMonth('date')
    ).values('month', 'channel', 'client_code').annotate(
        total=Sum('quantity')
    ).order_by('month')

    # Generate ALL months in period (even with no sales)
    from datetime import datetime as dt, timedelta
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

    # Build structure
    months = all_months if all_months else sorted(set(str(p['month'].strftime('%Y-%m')) for p in pivot))
    channels = {}
    for p in pivot:
        ch = p['channel'] or 'Без канала'
        cl = p['client_code'] or '—'
        month_key = p['month'].strftime('%Y-%m')
        if ch not in channels:
            channels[ch] = {}
        if cl not in channels[ch]:
            channels[ch][cl] = {}
        channels[ch][cl][month_key] = float(p['total'])

    # Add "Итого" as a collapsed total (all channels combined)
    total_by_month = {}
    for ch, clients in channels.items():
        for cl, months_data in clients.items():
            for m, val in months_data.items():
                total_by_month[m] = total_by_month.get(m, 0) + val

    collapsed = {'Итого': {'Все': total_by_month}}
    collapsed.update(channels)

    return JsonResponse({'months': months, 'channels': collapsed})


def task_stock_chart_api(request, pk):
    """API: returns daily stock levels (aggregated to division, gaps forward-filled).

    Stock import stores only days with a change (sparse). We therefore:
      1. Aggregate stock_quantity to the division level (sum across warehouses)
         for each date that actually has data.
      2. Walk the calendar from `start` to `end`. For a day with data we use
         that value; for a day without data we carry the LAST KNOWN value
         (forward-fill). A carried value of 0 is valid — it means the real
         on-hand stock was 0, not that the day is "missing". This keeps the
         DB minimal while producing a dense, smooth series on the fly.
    """
    task = get_object_or_404(AssortmentTask, pk=pk)
    if not _owns_task(request.user, task):
        return _forbidden(pk)
    from apps.stock.models import StockLevel
    from django.db.models import Sum
    from datetime import timedelta, datetime as dt

    params = task.params or {}
    date_from = params.get('date_from')
    date_to = params.get('date_to')

    _use_head = bool((task.params or {}).get('use_head_division', True))
    if _use_head:
        from apps.warehouses.models import Warehouse as _Wh
        _head_divs = list(_Wh.objects.filter(head_division=task.division).values_list('division', flat=True).distinct())
        if not _head_divs:
            _head_divs = [task.division]
        stock = StockLevel.objects.filter(division__in=_head_divs)
    else:
        stock = StockLevel.objects.filter(division=task.division)
    if date_from:
        stock = stock.filter(date__gte=date_from)
    if date_to:
        stock = stock.filter(date__lte=date_to)

    # Filter by SKU if provided (use exchange_code for stock)
    sku_id = request.GET.get('sku_id')
    if sku_id:
        from apps.nomenclature.models import SKU
        try:
            sku = SKU.objects.get(id=sku_id)
            stock = stock.filter(sku__exchange_code=sku.exchange_code)
        except SKU.DoesNotExist:
            pass

    # Aggregate to division per date (sum across warehouses that have data).
    daily = list(
        stock.values('date').annotate(stock_total=Sum('stock_quantity')).order_by('date')
    )

    # Determine the calendar window.
    if date_from and date_to:
        start = dt.strptime(date_from, '%Y-%m-%d').date() if isinstance(date_from, str) else date_from
        end = dt.strptime(date_to, '%Y-%m-%d').date() if isinstance(date_to, str) else date_to
    elif daily:
        start = daily[0]['date']
        end = daily[-1]['date']
    else:
        return JsonResponse({'data': []})

    # Map date -> aggregated value (only dates that exist in the data).
    known = {d['date']: float(d['stock_total'] or 0) for d in daily}

    # Forward-fill with last-known value (0 is a valid carried value).
    data = []
    last_known = 0.0
    current = start
    while current <= end:
        if current in known:
            last_known = known[current]
        # else: keep last_known (carry forward, including 0)
        data.append({'date': str(current), 'stock': last_known})
        current += timedelta(days=1)

    return JsonResponse({'data': data})


@login_required
def calculation_results(request):
    """Page showing calculation results for all tasks."""
    tasks = AssortmentTask.objects.filter(status='completed').select_related('warehouse').order_by('-created_at')
    return render(request, 'assortment/calculation_results.html', {'tasks': tasks})


def _run_bl_sql(cursor, where_sql, params_sql, selected_sql, extra_join="", exclude_pairs=None):
    """Run SQL query with a specific selected_sql filter and optional extra JOINs.

    exclude_pairs: set of (order_number, sku_id) tuples to exclude from the
    aggregation (e.g. outlier implementations removed by IQR smoothing).
    """
    # Build exclude filter BEFORE the f-string (f-string evaluates at creation time).
    exclude_filter = ""
    if exclude_pairs:
        pairs = list(exclude_pairs)
        placeholders = ",".join(["'%s:%s'" % (str(o), str(sk)) for o, sk in pairs])
        exclude_filter = " AND (CAST(s.order_number AS TEXT) || ':' || CAST(s.sku_id AS TEXT)) NOT IN (" + placeholders + ")"

    sql = f"""
        WITH order_data AS (
            SELECT s.order_number,
                   SUM(s.revenue) as revenue,
                   SUM(s.gross_profit) as profit,
                   SUM(s.quantity) as quantity,
                   CASE WHEN COUNT(DISTINCT s.sku_id) = COUNT(DISTINCT CASE WHEN s.sku_id IN ({selected_sql}) THEN s.sku_id END)
                        THEN 1 ELSE 0 END as is_fulfilled
            FROM sales_saleshistory s
            JOIN warehouses_warehouse w ON s.warehouse_id = w.id
            JOIN nomenclature_sku sku ON s.sku_id = sku.id
            {extra_join}
            WHERE {where_sql}{exclude_filter}
            GROUP BY s.order_number
        )
        SELECT
               SUM(CASE WHEN is_fulfilled = 1 THEN revenue ELSE 0 END) as fulfilled_revenue,
               SUM(revenue) as total_revenue,
               SUM(CASE WHEN is_fulfilled = 1 THEN profit ELSE 0 END) as fulfilled_profit,
               SUM(profit) as total_profit,
               SUM(CASE WHEN is_fulfilled = 1 THEN quantity ELSE 0 END) as fulfilled_quantity,
               SUM(quantity) as total_quantity,
               SUM(CASE WHEN is_fulfilled = 1 THEN 1 ELSE 0 END) as fulfilled_orders,
               COUNT(*) as total_orders
        FROM order_data
    """
    cursor.execute(sql, params_sql)
    row = cursor.fetchone()
    return {
        'revenue': float(row[0] or 0),
        'total_revenue': float(row[1] or 0),
        'profit': float(row[2] or 0),
        'total_profit': float(row[3] or 0),
        'quantity': float(row[4] or 0),
        'total_quantity': float(row[5] or 0),
        'orders': int(row[6] or 0),
        'total_orders': int(row[7] or 0),
    }

def _build_metrics(result_dict):
    """Add per-metric coverage_share to a result dict."""
    r = result_dict
    result_dict['coverage_share'] = {
        'revenue': (r['revenue'] / r['total_revenue'] * 100) if r['total_revenue'] > 0 else 0,
        'profit': (r['profit'] / r['total_profit'] * 100) if r['total_profit'] > 0 else 0,
        'quantity': (r['quantity'] / r['total_quantity'] * 100) if r['total_quantity'] > 0 else 0,
        'orders': (r['orders'] / r['total_orders'] * 100) if r['total_orders'] > 0 else 0,
    }


_CUT_REASONS = ('inactive', 'min_cut', 'iqr_cut_kept', 'iqr_cut_excluded', 'new_cut', 'iqr_cut')


def _cut_reasons(totals):
    """Вытащить отсечённые объёмы по причинам из набора totals (cleaning stats)."""
    out = {}
    for reason in _CUT_REASONS:
        v = totals.get(reason, {}) or {}
        out[reason] = {
            'revenue': float(v.get('revenue', 0) or 0),
            'profit': float(v.get('profit', 0) or 0),
            'qty': float(v.get('qty', 0) or 0),
            'orders': int(v.get('orders', 0) or 0),
        }
    return out


def _kept_coverage(metrics, kept):
    """Coverage (fulfilled/kept) — знаменатель = выручка, дошедшая до CP-SAT."""
    kr = float(kept.get('revenue', 0) or 0)
    kp = float(kept.get('profit', 0) or 0)
    kq = float(kept.get('qty', 0) or 0)
    ko = int(kept.get('orders', 0) or 0)
    return {
        'revenue': (metrics['revenue'] / kr * 100) if kr > 0 else 0,
        'profit': (metrics['profit'] / kp * 100) if kp > 0 else 0,
        'quantity': (metrics['quantity'] / kq * 100) if kq > 0 else 0,
        'orders': (metrics['orders'] / ko * 100) if ko > 0 else 0,
    }


def _inject_cut_blocks(metrics, totals):
    """Добавить в metrics очищенные покрытия (row 2) и блок отсечённых объёмов.

    Row 1 (исходный) — coverage_share остаётся как есть (fulfilled / все
    продажи активного ассортимента). Row 2 (очищенные продажи) —
    coverage_share_cleaned = fulfilled / (kept + iqr_cut), знаменатель =
    выручка, прошедшая min_sales_count. Это даёт процент, близкий к
    целевому CP-SAT.
    """
    kept = totals.get('kept', {}) or {}
    iqr = {}
    for _k in ('iqr_cut_kept', 'iqr_cut_excluded', 'iqr_cut'):
        _v = totals.get(_k, {}) or {}
        for _m in ('revenue', 'profit', 'qty', 'orders'):
            iqr[_m] = (iqr.get(_m, 0) or 0) + (_v.get(_m, 0) or 0)
    # Знаменатель row 2 = kept + iqr_cut (все прошедшие min_sales, до IQR).
    denom = {
        'revenue': float(kept.get('revenue', 0) or 0) + float(iqr.get('revenue', 0) or 0),
        'profit': float(kept.get('profit', 0) or 0) + float(iqr.get('profit', 0) or 0),
        'qty': float(kept.get('qty', 0) or 0) + float(iqr.get('qty', 0) or 0),
        'orders': int(kept.get('orders', 0) or 0) + int(iqr.get('orders', 0) or 0),
    }
    metrics['kept_revenue'] = float(kept.get('revenue', 0) or 0)  # kept (без выбросов) revenue
    metrics['kept_orders'] = int(kept.get('orders', 0) or 0)
    metrics['kept_plus_iqr_revenue'] = denom['revenue']
    metrics['cleaned_totals'] = {
        'revenue': denom['revenue'],
        'profit': denom['profit'],
        'quantity': denom['qty'],
        'orders': denom['orders'],
    }
    # coverage_share (row 1) НЕ перезаписываем — остаётся fulfilled / все продажи.
    # Row 2 (очищенные продажи) берётся из metrics.kept (SQL-запрос по kept orders+SKUs).
    # coverage_share (row 1) НЕ перезаписываем — остаётся fulfilled / все продажи.
    metrics['cut_off'] = _cut_reasons(totals)


def calculation_results_api(request, pk):
    """API: returns detailed calculation results with full metrics.

    Fulfilment is computed per business line using only SKU from that BL.
    For product groups, fulfilment is computed using the SKU set of the
    business line each product group belongs to.
    """
    task = get_object_or_404(AssortmentTask, pk=pk)
    if not _owns_task(request.user, task):
        return _forbidden(pk)
    from django.db import connection

    params = task.params or {}
    date_from = params.get('date_from')
    date_to = params.get('date_to')

    from apps.nomenclature.models import SKU

    # --- Common WHERE clause (without BL/PG JOINs) ---
    # Базовые фильтры (без kept) — для расчёта "все продажи активного ассортимента".
    _use_head = bool((task.params or {}).get('use_head_division', True))
    if _use_head:
        from apps.warehouses.models import Warehouse as _Wh
        _head_divs = list(_Wh.objects.filter(head_division=task.division).values_list('division', flat=True).distinct())
        if not _head_divs:
            _head_divs = [task.division]
        base_where_parts = ["w.division = ANY(%s)", "sku.is_active = TRUE", "sku.discontinued = FALSE"]
        base_params = [_head_divs]
    else:
        base_where_parts = ["w.division = %s", "sku.is_active = TRUE", "sku.discontinued = FALSE"]
        base_params = [task.division]
    if date_from:
        base_where_parts.append("s.date >= %s")
        base_params.append(str(date_from))
    if date_to:
        base_where_parts.append("s.date <= %s")
        base_params.append(str(date_to))
    channels = params.get('channels')
    if channels:
        placeholders = ','.join(['%s'] * len(channels))
        base_where_parts.append(f"s.channel IN ({placeholders})")
        base_params.extend(channels)
    # Исключаем новинки, если в настройках они не учитываются.
    include_new = params.get('include_new', True)
    new_products = set(task.result.get('new_products', []) or []) if (task.result or {}) else set()
    if not include_new and new_products:
        placeholders = ','.join(['%s'] * len(new_products))
        base_where_parts.append(f"sku.id NOT IN ({placeholders})")
        base_params.extend(sorted(new_products))
    base_where_sql = " AND ".join(base_where_parts)
    base_params_all = list(base_params)

    # Фильтр kept (очищенные продажи) — отдельный WHERE.
    dc_stats = (task.result or {}).get('data_cleaning', {}) or {}
    kept_order_numbers = set(dc_stats.get('kept_order_numbers', []) or [])
    from .cleaning import REASON_INACTIVE, REASON_MIN, REASON_NEW
    kept_sku_ids = set()
    for ri in AssortmentResultItem.objects.filter(task=task):
        reason = ri.exclusion_reason or ''
        if reason not in (REASON_INACTIVE, REASON_MIN, REASON_NEW):
            kept_sku_ids.add(ri.sku_id)
    if kept_order_numbers:
        kept_where_parts = list(base_where_parts) + ["s.order_number IN (%s)" % ",".join(["%s"] * len(kept_order_numbers))]
        kept_params = list(base_params) + sorted(kept_order_numbers)
    else:
        kept_where_parts = list(base_where_parts)
        kept_params = list(base_params)
    if kept_sku_ids:
        placeholders = ','.join(['%s'] * len(kept_sku_ids))
        kept_where_parts.append("sku.id IN (%s)" % placeholders)
        kept_params.extend(sorted(kept_sku_ids))
    # Исключить выбросные реализации (outlier_keys) из kept-выборки.
    outlier_keys = dc_stats.get('outlier_keys', []) or []
    # outlier_keys = [(bl, order, sku), ...]. Для SQL-фильтрации используем
    # только (order, sku), т.к. BL уже отфильтрован в where_sql.
    _outlier_set = set((str(k[1]), str(k[2])) for k in outlier_keys)
    kept_where_sql = " AND ".join(kept_where_parts)

    # --- Per-business-line breakdown ---
    mode = (request.GET.get('mode') or 'corrected').strip().lower()
    use_auto = (mode == 'auto')

    if use_auto:
        src_ids = set(AssortmentResultItem.objects.filter(task=task, auto_selected=True).values_list('sku_id', flat=True))
    else:
        src_ids = set(AssortmentResultItem.objects.filter(task=task, selected=True).values_list('sku_id', flat=True))

    active_ids = set(SKU.objects.filter(id__in=src_ids, is_active=True, discontinued=False).values_list('id', flat=True))
    bl_map = dict(SKU.objects.filter(id__in=active_ids).values_list('id', 'business_line__name'))
    bl_selected = {}
    for sid in active_ids:
        bln = bl_map.get(sid) or 'Без направления'
        bl_selected.setdefault(bln, set()).add(sid)
    fallback_to_global = not bl_selected
    global_active = set(active_ids)

    bl_totals = dc_stats.get('by_bl_totals', {}) or {}
    pg_totals = dc_stats.get('by_pg_totals', {}) or {}

    # --- Active-assortment counts taken FROM THE DOCUMENT (a snapshot), not from
    # the nomenclature. SKU.is_active changes over time, so reading it live would
    # make an old document report a number that differs from what was calculated.
    # The row set below covers EVERY SKU of the document (matrix and non-matrix).
    doc_rows = list(AssortmentResultItem.objects.filter(task=task).values_list(
        'sku_id', 'is_active_assortment'))
    doc_active_ids = {sid for sid, act in doc_rows if act}
    doc_active_total = len(doc_active_ids)
    # business line / product group names for the document's active SKUs
    doc_active_bl = {}
    doc_active_pg = {}
    for sid, bln, pgn in (SKU.objects.filter(id__in=doc_active_ids)
                          .values_list('id', 'business_line__name', 'product_group__name')):
        doc_active_bl[sid] = bln or 'Без направления'
        doc_active_pg[sid] = pgn or 'Без группы'

    with connection.cursor() as cursor:
        # Count total SKUs per business line
        total_sku_sql = """
            SELECT COALESCE(bl.name, 'Без направления') as bl_name,
                   COUNT(DISTINCT s.sku_id) as total_sku
            FROM sales_saleshistory s
            JOIN warehouses_warehouse w ON s.warehouse_id = w.id
            JOIN nomenclature_sku sku ON s.sku_id = sku.id
            LEFT JOIN nomenclature_businessline bl ON sku.business_line_id = bl.id
            WHERE %s
            GROUP BY bl.name
        """ % base_where_sql.replace("%s", "'%s'")
        # Proper parameterized version
        total_sku_sql = """
            SELECT COALESCE(bl.name, 'Без направления') as bl_name,
                   COUNT(DISTINCT s.sku_id) as total_sku
            FROM sales_saleshistory s
            JOIN warehouses_warehouse w ON s.warehouse_id = w.id
            JOIN nomenclature_sku sku ON s.sku_id = sku.id
            LEFT JOIN nomenclature_businessline bl ON sku.business_line_id = bl.id
            WHERE """ + base_where_sql + """
            GROUP BY bl.name
        """
        cursor.execute(total_sku_sql, base_params)
        total_sku_by_bl = {row[0]: int(row[1] or 0) for row in cursor.fetchall()}

        # Build by_bl: for each BL run query with its own selected_sql
        by_bl = []
        all_bl_names = sorted(total_sku_by_bl.keys(), key=lambda x: -total_sku_by_bl[x])

        bl_join = "LEFT JOIN nomenclature_businessline bl ON sku.business_line_id = bl.id"

        for bl_name in all_bl_names:
            if fallback_to_global:
                bl_sel = global_active
            else:
                bl_sel = bl_selected.get(bl_name, set())

            selected_sql = ",".join(str(s) for s in bl_sel) if bl_sel else "0"

            bl_where = base_where_sql + " AND COALESCE(bl.name, 'Без направления') = %s"
            bl_params = base_params + [bl_name]

            metrics_all = _run_bl_sql(cursor, bl_where, bl_params, selected_sql, extra_join=bl_join)
            metrics_all['name'] = bl_name
            metrics_all['sku_count'] = len(bl_sel)
            metrics_all['total_sku_count'] = total_sku_by_bl.get(bl_name, 0)
            metrics_all['active_sku_count'] = sum(1 for sid in doc_active_ids if doc_active_bl.get(sid) == bl_name)
            _build_metrics(metrics_all)
            _inject_cut_blocks(metrics_all, bl_totals.get(bl_name, {}))

            # Очищенные продажи (kept)
            kept_bl_where = kept_where_sql + " AND COALESCE(bl.name, 'Без направления') = %s"
            kept_bl_params = kept_params + [bl_name]
            metrics_kept = _run_bl_sql(cursor, kept_bl_where, kept_bl_params, selected_sql, extra_join=bl_join, exclude_pairs=_outlier_set)
            metrics_kept['name'] = bl_name
            metrics_kept['sku_count'] = len(bl_sel)
            metrics_kept['total_sku_count'] = total_sku_by_bl.get(bl_name, 0)
            metrics_kept['active_sku_count'] = sum(1 for sid in doc_active_ids if doc_active_bl.get(sid) == bl_name)
            _build_metrics(metrics_kept)

            metrics_all['cut_off'] = metrics_all.get('cut_off') or _cut_reasons(bl_totals.get(bl_name, {}))
            metrics_kept['cut_off'] = _cut_reasons(bl_totals.get(bl_name, {}))

            metrics = metrics_all  # обратная совместимость
            metrics['kept'] = metrics_kept
            metrics['name'] = bl_name
            metrics['sku_count'] = len(bl_sel)
            metrics['total_sku_count'] = total_sku_by_bl.get(bl_name, 0)
            metrics['active_sku_count'] = sum(1 for sid in doc_active_ids if doc_active_bl.get(sid) == bl_name)
            _inject_cut_blocks(metrics, bl_totals.get(bl_name, {}))

            by_bl.append(metrics)

        # --- Per-product-group breakdown ---
        # Build mapping: sku_id -> pg_name
        pg_join = "LEFT JOIN nomenclature_productgroup pg ON sku.product_group_id = pg.id"
        pg_sku_where = base_where_sql + " AND " + pg_join.replace("LEFT JOIN", "").strip()
        # Actually need proper join
        pg_sku_sql = """
            SELECT DISTINCT s.sku_id,
                   COALESCE(pg.name, 'Без группы') as pg_name
            FROM sales_saleshistory s
            JOIN warehouses_warehouse w ON s.warehouse_id = w.id
            JOIN nomenclature_sku sku ON s.sku_id = sku.id
            LEFT JOIN nomenclature_productgroup pg ON sku.product_group_id = pg.id
            WHERE """ + base_where_sql + """
        """
        cursor.execute(pg_sku_sql, base_params)
        sku_to_pg = {}
        for row in cursor.fetchall():
            sku_to_pg[int(row[0])] = row[1]

        # Group selected SKUs by product group
        pg_selected = {}
        for sku_id in global_active:
            pg_name = sku_to_pg.get(sku_id, 'Без группы')
            if pg_name not in pg_selected:
                pg_selected[pg_name] = set()
            pg_selected[pg_name].add(sku_id)

        # Count total SKUs per product group
        total_pg_sku_sql = """
            SELECT COALESCE(pg.name, 'Без группы') as pg_name,
                   COUNT(DISTINCT s.sku_id) as total_sku
            FROM sales_saleshistory s
            JOIN warehouses_warehouse w ON s.warehouse_id = w.id
            JOIN nomenclature_sku sku ON s.sku_id = sku.id
            LEFT JOIN nomenclature_productgroup pg ON sku.product_group_id = pg.id
            WHERE """ + base_where_sql + """
            GROUP BY pg.name
        """
        cursor.execute(total_pg_sku_sql, base_params)
        total_sku_by_pg = {row[0]: int(row[1] or 0) for row in cursor.fetchall()}

        by_pg = []
        all_pg_names = sorted(total_sku_by_pg.keys(), key=lambda x: -total_sku_by_pg[x])

        for pg_name in all_pg_names:
            pg_sel = pg_selected.get(pg_name, set())
            selected_sql = ",".join(str(s) for s in pg_sel) if pg_sel else "0"

            pg_where = base_where_sql + " AND COALESCE(pg.name, 'Без группы') = %s"
            pg_params = base_params + [pg_name]

            metrics_all = _run_bl_sql(cursor, pg_where, pg_params, selected_sql, extra_join=pg_join)
            metrics_all['name'] = pg_name
            metrics_all['sku_count'] = len(pg_sel)
            metrics_all['total_sku_count'] = total_sku_by_pg.get(pg_name, 0)
            metrics_all['active_sku_count'] = sum(1 for sid in doc_active_ids if doc_active_pg.get(sid) == pg_name)
            _build_metrics(metrics_all)
            _inject_cut_blocks(metrics_all, pg_totals.get(pg_name, {}))

            kept_pg_where = kept_where_sql + " AND COALESCE(pg.name, 'Без группы') = %s"
            kept_pg_params = kept_params + [pg_name]
            metrics_kept = _run_bl_sql(cursor, kept_pg_where, kept_pg_params, selected_sql, extra_join=pg_join, exclude_pairs=_outlier_set)
            metrics_kept['name'] = pg_name
            metrics_kept['sku_count'] = len(pg_sel)
            metrics_kept['total_sku_count'] = total_sku_by_pg.get(pg_name, 0)
            metrics_kept['active_sku_count'] = sum(1 for sid in doc_active_ids if doc_active_pg.get(sid) == pg_name)
            _build_metrics(metrics_kept)

            metrics = metrics_all
            metrics['kept'] = metrics_kept
            metrics['name'] = pg_name
            metrics['sku_count'] = len(pg_sel)
            metrics['total_sku_count'] = total_sku_by_pg.get(pg_name, 0)
            metrics['active_sku_count'] = sum(1 for sid in doc_active_ids if doc_active_pg.get(sid) == pg_name)
            _inject_cut_blocks(metrics, pg_totals.get(pg_name, {}))

            by_pg.append(metrics)

    # Overall totals
    total_rev = sum(bl['total_revenue'] for bl in by_bl)
    total_sku = sum(bl['total_sku_count'] for bl in by_bl)
    selected_sku = sum(bl['sku_count'] for bl in by_bl)
    active_sku = doc_active_total

    return JsonResponse({
        'task_id': task.id,
        'division': task.division,
        'date_from': date_from,
        'date_to': date_to,
        'target_coverage': float(task.target_coverage),
        'sku_count': selected_sku,
        'total_sku_count': total_sku,
        'active_sku_count': active_sku,
        'coverage': task.result.get('coverage', 0),
        'by_business_line': sorted(by_bl, key=lambda x: -x.get('total_revenue', 0)),
        'by_product_group': sorted(by_pg, key=lambda x: -x.get('total_revenue', 0)),
    })
EXPORT_COLUMNS = [
    # SKU info
    ('sku__exchange_code', 'Код обмена', 'Уникальный код номенклатуры в системе'),
    ('sku__article', 'Артикул', 'Артикул товара'),
    ('sku__name', 'Наименование', 'Полное наименование товара'),
    ('sku__unit_of_measure', 'Единица измерения', 'Базовая единица измерения (м2, шт, п.м.)'),
    ('sku__business_line__name', 'Направление', 'Бизнес-направление (Основной ассортимент и т.д.)'),
    ('sku__product_group__name', 'Товарная группа', 'Группа товаров (Бико, Керамогранит и т.д.)'),
    ('sku__series', 'Серия', 'Серия товара'),
    ('sku__size', 'Формат', 'Размер товара'),
    ('sku__colour', 'Цвет', 'Цвет товара'),
    ('sku__surface_type', 'Фактура', 'Тип поверхности (матовый, глянцевый)'),
    ('sku__price_segment', 'Сегмент', 'Ценовой сегмент (Premium, Medium, Economy)'),
    ('sku__shipping_place', 'Площадка отгрузки', 'Место отгрузки товара'),
    ('sku__flagship', 'Флагман', 'Признак флагманского товара'),
    ('sku__is_active', 'Акт. ассортимент', 'Товар в активном ассортименте'),
    ('division', 'Подразделение', 'Подразделение'),
    ('abc_comp', 'ABC комп', 'ABC комплексная классификация'),
    ('orders', 'Заказы', 'Количество заказов за период'),
    ('clients', 'Клиенты', 'Количество клиентов за период'),
    ('sku__package_type', 'Тип упаковки', 'Тип упаковки товара'),
    ('sku__unit_of_measure_ax', 'Ед.изм АХ', 'Единица измерения для АХ'),
    ('sku__collection_year', 'Год коллекции', 'Год коллекции товара'),
    ('sku__discontinued', 'Снят с пр-ва', 'Снят ли товар с производства'),
    ('sku__made_to_order', 'Под заказ', 'Производится ли под заказ'),
    # Optimization fields
    ('selected', 'Включен в матрицу', 'Включен ли товар в ассортиментную матрицу'),
    ('auto_selected', 'Автоматический выбор', 'Выбран автоматически алгоритмом оптимизации'),
    ('exclusion_reason', 'Причина исключения', 'Причина, по которой артикул не вошёл в матрицу (пусто, если в матрице)'),
    ('demand_value', 'Значение спроса', 'Значение спроса для оптимизации (заказы/объём/выручка/прибыль)'),
    ('demand_share', 'Доля спроса (%)', 'Доля в общем спросе подразделения'),
    ('is_new', 'Новинка', 'Признак новинки (первые поступления за период)'),
    ('abc_div', 'ABC', 'ABC классификация по подразделению (A/B/C)'),
    # Demand analysis
    ('demand_type', 'Тип спроса', 'Классификация спроса (Smooth/Erratic/Intermittent/Lumpy)'),
    ('adi', 'ADI', 'Средний интервал между продажами (рабочие дни)'),
    ('cv2', 'CV²', 'Квадрат коэффициента вариации'),
    # Forecast
    ('forecast_model', 'Модель прогноза', 'Выбранная модель прогнозирования'),
    ('mape', 'MAPE (%)', 'Средняя абсолютная ошибка прогноза'),
    ('forecast_m1', 'Прогноз мес.1', 'Прогноз продаж на первый месяц'),
    ('forecast_m2', 'Прогноз мес.2', 'Прогноз продаж на второй месяц'),
    ('forecast_m3', 'Прогноз мес.3', 'Прогноз продаж на третий месяц'),
    # Standards
    ('safety_stock', 'Страховой запас', 'Рассчитанный страховой запас'),
    ('reorder_point', 'Точка заказа', 'Уровень остатка для инициирования заказа'),
    ('max_stock', 'Макс. запас', 'Максимальный норматив хранения'),
    ('avg_daily_sales', 'Среднедн. продажи (факт)', 'Средние дневные продажи за период'),
    ('avg_daily_forecast', 'Среднедн. прогноз', 'Средний дневной прогноз'),
    ('lead_time_days', 'Lead Time (дни)', 'Время от заказа до поставки'),
    ('coverage_period_days', 'Покрытие (дни)', 'Период покрытия запасом'),
    # Packaging
    ('allowed_shipment_in_boxes', 'Коробочная отгрузка', 'Разрешена ли отгрузка в коробках'),
    ('standard_package_size', 'Размер паллеты', 'Размер стандартной упаковки (паллета)'),
    ('box_package_size', 'Размер коробки', 'Размер коробочной упаковки'),
    # Significance & local demand (added after initial export)
    ('core_significance', 'Значимость', 'Порог входа в матрицу (%)'),
    ('local_demand_index', 'Локальный спрос', 'Отношение продаж подразделения к группе компаний'),
    ('sku__collection', 'Коллекция', 'Коллекция товара'),
    ('ss_method', 'Метод СЗ', 'Метод расчёта страхового запаса'),
    ('period_sales_qty', 'Объём продаж (нат.)', 'Объём продаж за период в натуральных единицах'),
    ('period_revenue', 'Выручка', 'Выручка за период'),
    # User corrections
    ('comment', 'Комментарий', 'Пользовательский комментарий'),
    ('user_safety_stock', 'SS (ручн.)', 'Страховой запас, скорректированный вручную'),
    ('user_reorder_point', 'ROP (ручн.)', 'Точка заказа, скорректированная вручную'),
    ('user_max_stock', 'Макс (ручн.)', 'Макс. запас, скорректированный вручную'),
]

# Default columns to export
DEFAULT_EXPORT_COLUMNS = [
    'sku__exchange_code', 'sku__article', 'sku__name', 'sku__is_active', 'division',
    'sku__unit_of_measure', 'sku__business_line__name', 'sku__product_group__name',
    'sku__series', 'sku__collection', 'sku__size', 'sku__colour', 'sku__surface_type',
    'sku__price_segment', 'is_new', 'sku__flagship', 'abc_comp', 'orders', 'clients',
    'comment', 'selected', 'auto_selected', 'exclusion_reason', 'abc_div', 'demand_type', 'adi', 'cv2',
    'forecast_model', 'mape', 'forecast_m1', 'forecast_m2', 'forecast_m3',
    'safety_stock', 'reorder_point', 'max_stock',
    'core_significance', 'local_demand_index',
]


def _export_cell_style(col_key, value):
    """Map UI color indicators to openpyxl PatternFill/Font.

    Returns (fill, font) — fill is a PatternFill or None, font is a Font or None.
    Mirrors the exact color bands used in task_detail.html renderRow().
    """
    from openpyxl.styles import PatternFill, Font

    GREEN_BG = PatternFill(start_color='22C55E', end_color='22C55E', fill_type='solid')   # bg-green-600
    GREEN_MID = PatternFill(start_color='86EFAC', end_color='86EFAC', fill_type='solid')  # bg-green-400
    AMBER_BG = PatternFill(start_color='FDE047', end_color='FDE047', fill_type='solid')  # bg-amber-300
    RED_BG = PatternFill(start_color='F87171', end_color='F87171', fill_type='solid')     # bg-red-400
    BLUE_BG = PatternFill(start_color='3B82F6', end_color='3B82F6', fill_type='solid')    # bg-blue-500
    DARK_RED_BG = PatternFill(start_color='991B1B', end_color='991B1B', fill_type='solid')  # bg-red-800
    GRAY_BG = PatternFill(start_color='F3F4F6', end_color='F3F4F6', fill_type='solid')   # bg-gray-100
    WHITE_FONT = Font(color='FFFFFF')
    GREEN_FONT = Font(color='166534')   # text-green-950
    AMBER_FONT = Font(color='78350F')   # text-amber-950
    GRAY_FONT = Font(color='9CA3AF')    # text-gray-300
    BLACK_FONT = Font(color='000000')

    if col_key in ('abc_div', 'abc_comp'):
        if value == 'A': return (GREEN_BG, WHITE_FONT)
        if value == 'B': return (AMBER_BG, BLACK_FONT)
        if value == 'C': return (RED_BG, WHITE_FONT)
        if value == 'New': return (BLUE_BG, WHITE_FONT)

    if col_key in ('selected', 'auto_selected'):
        if value: return (GREEN_BG, WHITE_FONT)
        return (RED_BG, WHITE_FONT)

    if col_key == 'core_significance':
        if value is None: return (GRAY_BG, GRAY_FONT)
        try: v = float(value)
        except: return (None, None)
        if v <= 50: return (GREEN_BG, WHITE_FONT)
        if v <= 70: return (GREEN_MID, GREEN_FONT)
        if v <= 85: return (AMBER_BG, AMBER_FONT)
        return (RED_BG, WHITE_FONT)

    if col_key == 'local_demand_index':
        if value is None: return (GRAY_BG, GRAY_FONT)
        try: v = float(value)
        except: return (None, None)
        if v >= 1.5: return (GREEN_BG, WHITE_FONT)
        if v >= 1.2: return (GREEN_MID, GREEN_FONT)
        if v >= 0.5: return (AMBER_BG, AMBER_FONT)
        return (RED_BG, WHITE_FONT)

    if col_key in ('is_new', 'flagship', 'active_article', 'discontinued', 'made_to_order'):
        if value: return (GREEN_BG, WHITE_FONT)
        return (GRAY_BG, GRAY_FONT)

    return (None, None)


@login_required
def task_export(request, pk):
    """Show export column selection form."""
    task = get_object_or_404(AssortmentTask, pk=pk)
    if not _owns_task(request.user, task):
        return _forbidden(pk)

    if request.method == 'POST':
        selected_columns = request.POST.getlist('columns')
        if not selected_columns:
            messages.error(request, 'Выберите хотя бы одну колонку')
            return redirect('assortment:task_export', pk=pk)

        # Store selected columns in session
        request.session['export_columns'] = selected_columns
        return redirect('assortment:task_export_download', pk=pk)

    return render(request, 'assortment/task_export.html', {
        'task': task,
        'columns': EXPORT_COLUMNS,
        'default_columns': DEFAULT_EXPORT_COLUMNS,
    })


@login_required
def task_export_download(request, pk):
    """Generate and download Excel export."""
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    from django.http import HttpResponse
    from io import BytesIO

    task = get_object_or_404(AssortmentTask, pk=pk)
    if not _owns_task(request.user, task):
        return _forbidden(pk)
    selected_columns = request.session.get('export_columns', DEFAULT_EXPORT_COLUMNS)

    # Build column map
    col_map = {col[0]: col[1] for col in EXPORT_COLUMNS}

    # Create workbook
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = f'Оптимизация #{task.id}'

    # Header style
    header_font = Font(bold=True, color='FFFFFF', size=10)
    header_fill = PatternFill(start_color='4472C4', end_color='4472C4', fill_type='solid')
    header_align = Alignment(horizontal='center', vertical='center', wrap_text=True)

    # Write headers
    for col_idx, col_key in enumerate(selected_columns, 1):
        cell = ws.cell(row=1, column=col_idx, value=col_map.get(col_key, col_key))
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_align

    # Get data: all rows from AssortmentResultItem (the full document),
    # norms looked up from AssortmentStandard via result_item link
    from .models import AssortmentResultItem
    result_items = AssortmentResultItem.objects.filter(task=task).select_related(
        'sku', 'sku__business_line', 'sku__product_group'
    ).order_by('sku__exchange_code')

    # Map AssortmentStandard by sku_id for norms lookup
    std_map = {r['sku_id']: r for r in
               AssortmentStandard.objects.filter(task=task)
               .values('sku_id', 'safety_stock', 'reorder_point', 'max_stock',
                       'forecast_model', 'mape', 'forecast_m1', 'forecast_m2',
                       'forecast_m3', 'avg_daily_sales', 'avg_daily_forecast',
                       'lead_time_days', 'coverage_period_days',
                       'allowed_shipment_in_boxes', 'standard_package_size',
                       'box_package_size', 'is_new', 'user_safety_stock',
                       'user_reorder_point', 'user_max_stock',
                       'demand_type', 'adi', 'cv2', 'comment',
                       'ss_method', 'period_sales_qty', 'period_revenue')}

    # Write data rows
    for row_idx, ri in enumerate(result_items, 2):
        sku = ri.sku
        std = std_map.get(ri.sku_id, {})
        for col_idx, col_key in enumerate(selected_columns, 1):
            # Handle nested fields (sku__field)
            if col_key.startswith('sku__'):
                parts = col_key.split('__')
                obj = ri
                for part in parts:
                    obj = getattr(obj, part, None)
                    if obj is None:
                        break
                value = str(obj) if obj is not None else ''
            elif col_key in ('core_significance', 'local_demand_index', 'selected', 'auto_selected', 'exclusion_reason'):
                value = getattr(ri, col_key, None)
                if value is None:
                    value = ''
            elif col_key in ('abc_div', 'abc_comp'):
                # abc_div / abc_comp live in task.result (the optimization
                # output), not on AssortmentResultItem — reading them with
                # getattr would silently yield ''.
                r = task.result or {}
                d = r.get(col_key, {})
                value = d.get(str(ri.sku_id), '')
            elif col_key == 'orders':
                r = task.result or {}
                d = r.get('order_counts', {})
                value = d.get(str(ri.sku_id), 0)
            elif col_key == 'clients':
                r = task.result or {}
                d = r.get('client_counts', {})
                value = d.get(str(ri.sku_id), 0)
            elif col_key == 'is_new':
                value = std.get('is_new', False)
            elif col_key in ('safety_stock', 'reorder_point', 'max_stock',
                            'forecast_model', 'mape', 'forecast_m1', 'forecast_m2',
                            'forecast_m3', 'avg_daily_sales', 'avg_daily_forecast',
                            'lead_time_days', 'coverage_period_days',
                            'allowed_shipment_in_boxes', 'standard_package_size',
                            'box_package_size', 'user_safety_stock',
                            'user_reorder_point', 'user_max_stock',
                            'demand_type', 'adi', 'cv2', 'comment',
                            'ss_method', 'period_sales_qty', 'period_revenue'):
                value = std.get(col_key, '')
                if value is None:
                    value = ''
            elif col_key == 'division':
                value = task.division
            else:
                value = getattr(ri, col_key, '')
                if value is None:
                    value = ''

            ws.cell(row=row_idx, column=col_idx, value=value)
            fill, font = _export_cell_style(col_key, value)
            cell = ws.cell(row=row_idx, column=col_idx)
            if fill is not None:
                cell.fill = fill
            if font is not None:
                cell.font = font
    for col_idx, col_key in enumerate(selected_columns, 1):
        max_length = len(col_map.get(col_key, col_key))
        for row_idx in range(2, min(52, len(result_items) + 2)):  # Sample first 50 rows
            cell_value = str(ws.cell(row=row_idx, column=col_idx).value or '')
            max_length = max(max_length, len(cell_value))
        ws.column_dimensions[openpyxl.utils.get_column_letter(col_idx)].width = min(max_length + 2, 40)

    # Freeze header row
    ws.freeze_panes = 'A2'

    # Save to response
    output = BytesIO()
    wb.save(output)
    output.seek(0)

    response = HttpResponse(
        output.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    filename = f'optimization_{task.id}_{task.division}_{task.created_at.strftime("%Y%m%d")}.xlsx'
    response['Content-Disposition'] = f'attachment; filename="{filename}"'

    return response
