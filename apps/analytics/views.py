"""Dashboard API: cross-division comparison of assortment optimisation results.

Design notes
------------
* Window: the last 12 months present in the data (not "today - 12 months"), so
  the dashboard shows a full period even when data loading lags behind.
* Only divisions that actually have sales are listed - the registry holds 41
  divisions but today only two carry transactions, and empty rows would be noise.
* Quantities are reported in their natural units (м2 / шт / рул) and never summed
  across units, because м2 + шт is meaningless. Revenue and gross profit are money.
* Coverage in days = stock on the snapshot date / average daily sales over the
  window; turnover = window days / coverage. A division without sales has no
  coverage (None), never 0, so the UI can show "нет данных" instead of "0 дней".
* Money valuation of stock is deliberately NOT calculated: SKU has no cost or
  price field, and valuing stock at the selling price would be misleading.
"""

from collections import OrderedDict
from datetime import date, timedelta

from django.contrib.auth.decorators import login_required
from django.db.models import Count, Sum, Max, Min
from django.db.models.functions import TruncMonth
from django.http import JsonResponse
from django.shortcuts import render

from apps.core import access


@login_required
def dashboard(request):
    return render(request, 'analytics/dashboard.html')


def _f(value):
    """Decimal/int -> float, keeping None as None (a real 'no data' signal)."""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _window():
    """(start, end) = the last 12 months that exist in the sales data."""
    from apps.sales.models import SalesHistory
    bounds = SalesHistory.objects.aggregate(a=Min('date'), b=Max('date'))
    end = bounds['b'] or date.today()
    return end - timedelta(days=364), end


# Canonical label for the merged distribution channel.
MERGED_LABEL = 'Дистриб. и розница'


def merge_channel(name):
    """Fold the two spellings of the distribution channel into one bucket.

    The export contains both «Дистриб. и Розница» and «Дистр и розница.» - the
    same channel differing only in punctuation and a missing letter. Splitting
    them halves every client's share and makes the 5% rule meaningless, so they
    are merged; the original spellings are reported back for transparency.

    Matching is case-insensitive but the label keeps its original spelling, so
    «Строители» does not come back as «строители».
    """
    raw = (name or '').strip()
    low = raw.lower()
    if 'розниц' in low and 'дист' in low:
        return MERGED_LABEL
    return raw or '(канал не указан)'




@login_required
@access.division_required
def dashboard_api(request):
    """Everything the dashboard renders, in one round trip."""
    from apps.assortment.models import AssortmentTask, AssortmentResultItem
    from apps.sales.models import SalesHistory
    from apps.stock.models import StockLevel
    from apps.storage_standards.models import AssortmentStandard
    from apps.nomenclature.models import SKU

    start, end = _window()
    window_days = (end - start).days or 1

    threshold = 0.05
    try:
        raw = request.GET.get('client_share')
        if raw:
            threshold = max(0.005, min(0.50, float(raw)))
    except (TypeError, ValueError):
        pass

    sales = SalesHistory.objects.filter(date__gte=start, date__lte=end)
    stock_latest = StockLevel.objects.aggregate(m=Max('date'))['m']

    # --- divisions that actually trade -------------------------------------
    division_rows = list(
        sales.exclude(warehouse__division=None).exclude(warehouse__division='')
        .values('warehouse__division')
        .annotate(revenue=Sum('revenue'), profit=Sum('gross_profit'),
                  qty=Sum('quantity'), rows=Count('id'))
        .order_by('-revenue')
    )
    divisions = [r['warehouse__division'] for r in division_rows]

    # --- task per division -------------------------------------------------
    # The newest task is not always the most useful one: a matrix can be built
    # while its standards are still zero (tasks 68/69 were in that state). Show
    # the newest task that actually has standards, and report the newer
    # uncalculated one as a warning so the user is not misled.
    newest_by_div, calculated_by_div = {}, {}
    for t in AssortmentTask.objects.filter(division__in=divisions).order_by('id'):
        newest_by_div[t.division] = t
        if AssortmentStandard.objects.filter(task=t).exclude(safety_stock=0).exists():
            calculated_by_div[t.division] = t
    task_by_div = {d: calculated_by_div.get(d) or newest_by_div.get(d) for d in divisions}
    pending_by_div = {
        d: newest_by_div[d].pk
        for d in divisions
        if d in newest_by_div and d in calculated_by_div
        and newest_by_div[d].pk != calculated_by_div[d].pk
    }

    # --- per-division figures ----------------------------------------------
    cards = []
    for div in divisions:
        div_sales = sales.filter(warehouse__division=div)

        # natural units: never mix м2 / шт / рул
        qty_by_unit = OrderedDict()
        for u in div_sales.values('sku__unit_of_measure').annotate(q=Sum('quantity')).order_by('-q'):
            qty_by_unit[u['sku__unit_of_measure'] or '(без ед.)'] = _f(u['q']) or 0.0

        stock_by_unit = OrderedDict()
        if stock_latest:
            rows = (StockLevel.objects
                    .filter(date=stock_latest, warehouse__division=div)
                    .values('sku__unit_of_measure').annotate(q=Sum('stock_quantity')))
            for u in rows:
                stock_by_unit[u['sku__unit_of_measure'] or '(без ед.)'] = _f(u['q']) or 0.0

        total_qty = sum(qty_by_unit.values())
        total_stock = sum(stock_by_unit.values())
        daily = total_qty / window_days if total_qty else None
        coverage = (total_stock / daily) if daily else None
        turnover = (window_days / coverage) if coverage else None

        # assortment / standards for the newest task of this division
        in_matrix = total_skus = is_new = 0
        ss_total = rop_total = max_total = 0.0
        ss_by_unit = OrderedDict()
        mape_avg = None
        standards_ready = False
        task_info = None
        task = task_by_div.get(div)
        if task:
            total_skus = AssortmentStandard.objects.filter(task=task).count()
            in_matrix = AssortmentResultItem.objects.filter(task=task, selected=True).count()
            std = AssortmentStandard.objects.filter(task=task)
            agg = std.aggregate(ss=Sum('safety_stock'), rop=Sum('reorder_point'),
                                mx=Sum('max_stock'), mape=Sum('mape'), n=Count('id'))
            ss_total = _f(agg['ss']) or 0.0
            rop_total = _f(agg['rop']) or 0.0
            max_total = _f(agg['mx']) or 0.0
            is_new = std.filter(is_new=True).count()
            if agg['n']:
                mape_avg = (_f(agg['mape']) or 0.0) / agg['n']
            # "standards are calculated" == at least one non-zero safety stock.
            # Two tasks currently hold a matrix but no standards; reporting them
            # as zeros would read as "no stock needed" instead of "not calculated".
            standards_ready = std.exclude(safety_stock=0).exists()
            if standards_ready:
                rows = (std.exclude(safety_stock=0)
                        .values('sku__unit_of_measure').annotate(q=Sum('safety_stock')))
                for u in rows:
                    ss_by_unit[u['sku__unit_of_measure'] or '(без ед.)'] = _f(u['q']) or 0.0
            params = task.params or {}
            task_info = {
                'id': task.pk,
                'status': task.status,
                'pending_task_id': pending_by_div.get(div),
                'period': f"{params.get('date_from', '')} — {params.get('date_to', '')}",
                'criterion': task.get_optimization_criterion_display(),
                'standards_ready': standards_ready,
                'completed_at': task.completed_at.isoformat() if task.completed_at else None,
            }

        cards.append(OrderedDict([
            ('division', div),
            ('revenue', _f(next((r['revenue'] for r in division_rows
                                 if r['warehouse__division'] == div), 0)) or 0.0),
            ('profit', _f(next((r['profit'] for r in division_rows
                                if r['warehouse__division'] == div), 0)) or 0.0),
            ('qty_total', total_qty),
            ('sales_rows', next((r['rows'] for r in division_rows
                                 if r['warehouse__division'] == div), 0)),
            ('qty_by_unit', qty_by_unit),
            ('stock_by_unit', stock_by_unit),
            ('stock_total', total_stock),
            ('daily_qty', daily),
            ('coverage_days', coverage),
            ('turnover', turnover),
            ('task', task_info),
            ('in_matrix', in_matrix),
            ('total_skus', total_skus),
            ('matrix_share', (in_matrix / total_skus) if total_skus else None),
            ('safety_stock', ss_total),
            ('ss_by_unit', ss_by_unit),
            ('reorder_point', rop_total),
            ('max_stock', max_total),
            ('mape_avg', mape_avg),
            ('is_new', is_new),
            ('is_new_share', (is_new / total_skus) if total_skus else None),
        ]))

    # --- comparison table (one row per division) ---------------------------
    comparison = [{
        'division': c['division'],
        'in_matrix': c['in_matrix'],
        'total_skus': c['total_skus'],
        'matrix_share': c['matrix_share'],
        'revenue': c['revenue'],
        'profit': c['profit'],
        'qty_total': c['qty_total'],
        'stock_total': c['stock_total'],
        'coverage_days': c['coverage_days'],
        'turnover': c['turnover'],
        'mape_avg': c['mape_avg'],
        'is_new_share': c['is_new_share'],
        'standards_ready': bool(c['task'] and c['task']['standards_ready']),
    } for c in cards]

    # --- monthly trend per division ---------------------------------------
    trend = {}
    rows = (sales.exclude(warehouse__division=None)
            .values('warehouse__division')
            .annotate(month=TruncMonth('date'), revenue=Sum('revenue'), qty=Sum('quantity'))
            .order_by('month'))
    for row in rows:
        trend.setdefault(row['warehouse__division'], []).append({
            'month': row['month'].strftime('%Y-%m'),
            'revenue': _f(row['revenue']) or 0.0,
            'qty': _f(row['qty']) or 0.0,
        })

    # --- clients per sales channel, those above the share threshold --------
    client_blocks = _clients_by_channel(sales, threshold)

    # --- standards split by the selected grouping --------------------------
    scopes = _scopes(request)

    return JsonResponse({
        'window': {'start': start.isoformat(), 'end': end.isoformat(), 'days': window_days},
        'stock_date': stock_latest.isoformat() if stock_latest else None,
        'divisions': divisions,
        'cards': cards,
        'comparison': comparison,
        'trend': trend,
        'clients': client_blocks,
        'client_threshold': threshold,
        'groupings': _groupings(),
        'scopes': scopes,
        'sku_total': SKU.objects.filter(is_active=True).count(),
    })


def _clients_by_channel(sales, threshold):
    """Per channel: clients above the share threshold, plus an 'others' bucket.

    The 'others' row matters: without it a channel with two big clients looks as
    if those two were the whole channel.
    """
    from django.db.models.functions import Coalesce

    # channel totals (merged spellings)
    totals = {}
    variants = {}
    for name, rev in sales.values('channel').annotate(rev=Sum('revenue')).values_list('channel', 'rev'):
        key = merge_channel(name)
        totals[key] = totals.get(key, 0.0) + (_f(rev) or 0.0)
        variants.setdefault(key, set()).add(name or '')

    blocks = []
    biggest = max(totals.values()) if totals else 0.0
    for key, ch_rev in sorted(totals.items(), key=lambda kv: -kv[1]):
        # Skip channels that carry no real business (empty name, or a rounding
        # error's worth of sales) - they would add rows and distort the table.
        if ch_rev <= 0 or ch_rev < 0.002 * biggest:
            continue
        raw = [v for v in variants[key] if v]
        base = sales.filter(channel__in=raw) if raw else sales.none()

        agg = (base.values('client_code')
               .annotate(revenue=Sum('revenue'), profit=Sum('gross_profit'),
                         qty=Sum('quantity'))
               .order_by('-revenue'))
        kept = []
        other_rev = other_qty = other_profit = 0.0
        for row in agg.iterator():
            rev = _f(row['revenue']) or 0.0
            if rev > threshold * ch_rev:
                kept.append({
                    'client': row['client_code'] or '(без кода)',
                    'channel': key,
                    'revenue': rev,
                    'profit': _f(row['profit']) or 0.0,
                    'qty': _f(row['qty']) or 0.0,
                    'share': rev / ch_rev,
                })
            else:
                other_rev += rev
                other_qty += _f(row['qty']) or 0.0
                other_profit += _f(row['profit']) or 0.0
        blocks.append({
            'channel': key,
            'channel_variants': sorted(v for v in variants[key] if v),
            'channel_revenue': ch_rev,
            'threshold': threshold,
            'clients': kept,
            'others': {
                'revenue': other_rev,
                'qty': other_qty,
                'profit': other_profit,
                'share': (other_rev / ch_rev) if ch_rev else None,
            },
        })
    return blocks


def _groupings():
    """Dimensions offered by the 'group by' switch on the dashboard."""
    from apps.storage_standards.models import AssortmentStandard
    from apps.assortment.models import AssortmentTask
    from apps.nomenclature.models import SKU

    # Same rule as the cards/scopes: the newest task may hold a matrix without
    # standards, which would yield an empty ABC list in the switcher.
    tasks = list(AssortmentTask.objects.order_by('-id').values_list('pk', flat=True)[:12])
    source = None
    for pk in tasks:
        if AssortmentStandard.objects.filter(task_id=pk).exclude(safety_stock=0).exists():
            source = [pk]
            break
    qs = AssortmentStandard.objects.filter(task__in=source or tasks[:1])

    def uniq(field):
        return sorted({v for (v,) in qs.values_list(field).distinct() if v})

    return {
        'abc': [{'key': k, 'label': f'ABC {k}'} for k in uniq('abc_div')],
        'demand_type': [{'key': k, 'label': k} for k in uniq('demand_type')],
        'ss_method': [{'key': k, 'label': k} for k in uniq('ss_method')],
        'business_line': [{'key': k, 'label': k} for k in
                          sorted({v for (v,) in
                                  SKU.objects.values_list('business_line__name').distinct() if v})],
        'product_group': [{'key': k, 'label': k} for k in
                          sorted({v for (v,) in
                                  SKU.objects.values_list('product_group__name').distinct() if v})],
    }


GROUP_LABELS = {
    'abc': 'Группа ABC',
    'demand_type': 'Тип спроса',
    'ss_method': 'Метод страхового запаса',
    'business_line': 'Бизнес-направление',
    'product_group': 'Товарная группа',
    'all': 'Все SKU',
}


def _scopes(request):
    """Standards split by the selected grouping, per division.

    A division without a calculated task reports an empty list rather than zeros,
    so "not calculated" is never mistaken for "no stock".
    """
    from apps.storage_standards.models import AssortmentStandard
    from apps.assortment.models import AssortmentTask

    mode = (request.GET.get('group_by') or 'abc').strip() or 'abc'

    def bucket_key(row):
        if mode == 'abc':
            return row.get('abc_div') or '—'
        if mode == 'demand_type':
            return row.get('demand_type') or '—'
        if mode == 'ss_method':
            return row.get('ss_method') or '—'
        if mode == 'business_line':
            return row.get('bl') or '—'
        if mode == 'product_group':
            return row.get('pg') or '—'
        return 'Все SKU'

    # Same rule as the cards: prefer the newest task that actually has standards,
    # otherwise the split would show a single '—' bucket full of zeros.
    newest, calculated = {}, {}
    for t in AssortmentTask.objects.order_by('id'):
        newest[t.division] = t
        if AssortmentStandard.objects.filter(task=t).exclude(safety_stock=0).exists():
            calculated[t.division] = t
    chosen = {d: calculated.get(d) or newest.get(d) for d in newest}

    by_division = {}
    for div, task in chosen.items():
        if task is None:
            continue
        qs = AssortmentStandard.objects.filter(task=task)
        calculated = qs.exclude(safety_stock=0).exists()
        buckets = {}
        rows = (qs.values('abc_div', 'demand_type', 'ss_method',
                          'sku__business_line__name', 'sku__product_group__name')
                .annotate(n=Count('id'), ss=Sum('safety_stock'),
                          mx=Sum('max_stock'), rop=Sum('reorder_point')))
        for row in rows:
            row['bl'] = row.get('sku__business_line__name')
            row['pg'] = row.get('sku__product_group__name')
            key = bucket_key(row)
            b = buckets.setdefault(key, {'label': key, 'skus': 0,
                                         'safety_stock': 0.0, 'max_stock': 0.0,
                                         'reorder_point': 0.0})
            b['skus'] += row['n']
            b['safety_stock'] += _f(row['ss']) or 0.0
            b['max_stock'] += _f(row['mx']) or 0.0
            b['reorder_point'] += _f(row['rop']) or 0.0

        ordered = sorted(buckets.values(),
                         key=lambda b: (-b['safety_stock'], b['label']))
        if mode == 'abc':
            order = {'A': 0, 'B': 1, 'C': 2, '—': 9}
            ordered.sort(key=lambda b: (order.get(b['label'], 5), -b['safety_stock']))

        by_division[div] = {
            'task_id': task.pk,
            'standards_ready': calculated,
            'buckets': ordered[:12],
        }

    return {'mode': mode, 'label': GROUP_LABELS.get(mode, mode), 'by_division': by_division}


@login_required
@access.division_required
def kpi_api(request):
    """Legacy KPI endpoint kept for the old dashboard widgets."""
    from apps.nomenclature.models import SKU
    from apps.sales.models import SalesHistory
    from apps.assortment.models import AssortmentResultItem

    monthly = list(
        SalesHistory.objects.annotate(month=TruncMonth('date'))
        .values('month').annotate(total=Sum('revenue')).order_by('month')
    )
    for m in monthly:
        m['month'] = m['month'].isoformat() if m['month'] else None
        m['total'] = float(m['total'] or 0)

    return JsonResponse({
        'total_skus': SKU.objects.filter(is_active=True).count(),
        'total_sales_records': SalesHistory.objects.count(),
        'total_revenue': float(SalesHistory.objects.aggregate(
            t=Sum('revenue'))['t'] or 0),
        'assortment_count': AssortmentResultItem.objects.filter(selected=True).count(),
        'monthly_sales': monthly,
    })
