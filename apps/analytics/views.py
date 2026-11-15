"""Dashboard: cross-division comparison of assortment optimisation results.

Everything here is deterministic - plain SQL over the database. No model, no
heuristics: the dashboard must work on the production server where nothing but
the application itself is available.

Rules that apply to the whole page
----------------------------------
* One period, one group selection and one division selection apply to EVERY
  division at once. Comparing divisions over different periods would be
  meaningless, so the period is global by design.
* Quantities are reported in their natural units (м2 / шт / рул) and never summed
  across units - м2 + шт means nothing.
* Stock is never valued in money: SKU has no cost field, and valuing stock at the
  selling price would mislead.
* "No data" is shown as such, never as 0. A blank block means "not calculated",
  which is a different fact from "calculated as zero".
* One division + one period can have several optimisation documents (they may
  even use different criteria). The newest document that actually has standards
  wins; the criterion it used is reported so the choice is visible.

Only divisions that actually trade are listed - the registry holds 41 divisions,
but today two carry transactions and empty rows would be noise.
"""

import calendar
from collections import OrderedDict
from datetime import date, timedelta

from django.contrib.auth.decorators import login_required
from django.db.models import Count, Sum, Max, Min, Q
from django.db.models.functions import TruncMonth
from django.http import JsonResponse
from django.shortcuts import render

from apps.core import access


@login_required
def dashboard(request):
    return render(request, 'analytics/dashboard.html')


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def _f(v):
    """Decimal/int -> float, keeping None as None (a real 'no data' signal)."""
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _csv(value, absent_ok=True):
    """'a, b ,c' -> ['a','b','c'].

    Returns None when the parameter is absent and absent_ok is set, so callers can
    tell "not filtered" from "filtered to nothing". Without that distinction an
    empty selection was indistinguishable from no selection, and unticking every box
    silently showed the full list instead of an empty one - which is what made the
    group filter look like it applied and then snapped back.
    """
    if value is None and absent_ok:
        return None
    return [x.strip() for x in (value or '').split(',') if x.strip()]


MERGED_LABEL = 'Дистриб. и розница'


def merge_channel(name):
    """Fold the two spellings of the distribution channel into one bucket.

    The export contains both «Дистриб. и Розница» and «Дистр и розница.» - the
    same channel differing only in punctuation and a missing letter. Splitting
    them halves every client's share and makes the 5% rule meaningless, so they
    are merged and the original spellings are reported back for transparency.

    Matching is case-insensitive; the label keeps its original spelling.
    """
    raw = (name or '').strip()
    low = raw.lower()
    if 'розниц' in low and 'дист' in low:
        return MERGED_LABEL
    return raw or '(канал не указан)'


# Thresholds for the deterministic "needs attention" rules. Fixed numbers, not
# tuned per division: the same yardstick must apply everywhere.
OVERSTOCK_X = 5.0        # stock above 5x the safety stock
UNDERSTOCK_X = 0.2        # stock below 0.2x the safety stock
COVERAGE_OK = (30, 90)    # healthy stock coverage in days
PERIOD_PRESETS = [3, 6, 12, 24]

# How many articles one response carries. The table is a scroller, not a
# report to print, and the full list is ~4.7k rows / 3 MB.
SKU_PAGE_SIZE = 400


def _data_window():
    """(first, last) date present in the sales data."""
    from apps.sales.models import SalesHistory
    b = SalesHistory.objects.aggregate(a=Min('date'), z=Max('date'))
    return b['a'] or date.today(), b['z'] or date.today()


def _resolve_period(request):
    """Period chosen by the user, clamped to what the data actually holds."""
    first, last = _data_window()
    # Default window: the last 12 calendar months, matching what the "12" button asks
    # for. Previously 364 days, which produced a start date in the wrong month.
    _y, _m = last.year, last.month - 11
    while _m <= 0:
        _m += 12
        _y -= 1
    start, end = date(_y, _m, 1), last

    raw = (request.GET.get('period') or '12').strip()
    months = None
    if raw.isdigit():
        months = int(raw)
    if raw == 'custom':
        try:
            s = request.GET.get('from')
            e = request.GET.get('to')
            if s and e:
                start = date.fromisoformat(s)
                end = date.fromisoformat(e)
        except (ValueError, TypeError):
            months = 12
    if months:
        # Calendar months, not "months x 30 days". Twelve months back from
        # 2026-06-30 is 2025-07-01 - a whole calendar year - while 360 days back is
        # 2025-07-05, a window that starts and ends in the same day of the month and
        # silently drops five days. The reader asking for "12 месяцев" means the
        # calendar year, and the dashboard label says so.
        y, m = end.year, end.month - (months - 1)
        while m <= 0:
            m += 12
            y -= 1
        start = date(y, m, 1)
    if start > end:
        start, end = end, start
    # never promise data that does not exist
    if start < first:
        start = first
    return start, end, last


def _period_choices(first, last):
    out = []
    for m in PERIOD_PRESETS:
        s = last - timedelta(days=m * 30)
        out.append({'value': str(m), 'label': f'{m} мес.',
                    'available': s >= first,
                    'from': max(s, first).isoformat()})
    return out


def _snapshot_date(request, end):
    """Stock snapshot: the last complete stock day on or before the period end.

    Picking the literal latest date is not safe: some days in the export are
    truncated (a handful of rows when the month has hundreds), and using one of
    those reports a stock level that never existed. A day counts as usable when it
    holds at least 40% of the rows of the median day in its own month, which is
    the rule the monthly breakdown uses too - so the period-end figure and the
    last month row of the breakdown can never disagree.
    """
    from apps.stock.models import StockLevel

    rows = (StockLevel.objects.filter(date__lte=end)
            .values('date').annotate(n=Count('id')).order_by('date'))
    by_date = [(r['date'], r['n']) for r in rows]
    if not by_date:
        # No stock has ever been loaded. Return None explicitly: there is no
        # snapshot to take, and callers must treat "no stock data" as a zero
        # balance rather than letting the value reach an ORM filter
        # (`date__lte=None` raises "Cannot use None as a query value").
        return None

    by_month = {}
    for d, n in by_date:
        by_month.setdefault(d.strftime('%Y-%m'), []).append((d, n))
    last_m = max(by_month)
    entries = by_month[last_m]
    counts = sorted(n for _, n in entries)
    median = counts[len(counts) // 2] or 1
    floor = max(1, int(median * 0.4))
    full = sorted([e for e in entries if e[1] >= floor], key=lambda e: e[0])
    if full:
        return full[-1][0]
    # the final month has nothing usable; step back a month and repeat
    prev = sorted(by_month)[-2] if len(by_month) > 1 else None
    if prev:
        entries = by_month[prev]
        counts = sorted(n for _, n in entries)
        median = counts[len(counts) // 2] or 1
        full = sorted([e for e in entries if e[1] >= max(1, int(median * 0.4))],
                      key=lambda e: e[0])
        if full:
            return full[-1][0]
    return max(by_date)[0]


# --------------------------------------------------------------------------
def _pick_task(division, period_from, period_to):
    """The document to report standards from.

    Several documents may cover the same division and period (they can use
    different optimisation criteria). Prefer the newest one whose standards are
    actually calculated, and prefer one that matches the selected period.
    """
    from apps.assortment.models import AssortmentTask
    from apps.storage_standards.models import AssortmentStandard

    newest = calculated = matched = None
    for t in AssortmentTask.objects.filter(division=division).order_by('id'):
        newest = t
        p = t.params or {}
        if not AssortmentStandard.objects.filter(task=t).exclude(safety_stock=0).exists():
            continue
        calculated = t
        if p.get('date_from') == period_from and p.get('date_to') == period_to:
            matched = t
            break
    return matched or calculated or newest


def _task_info(task):
    """What the dashboard needs to know about a document (no id chatter)."""
    from apps.storage_standards.models import AssortmentStandard
    if task is None:
        return {'exists': False, 'standards_ready': False}
    p = task.params or {}
    std = AssortmentStandard.objects.filter(task=task)
    ready = std.exclude(safety_stock=0).exists() if std.count() else False
    return {
        'exists': True,
        'standards_ready': ready,
        'period': f"{p.get('date_from', '')} — {p.get('date_to', '')}",
        'criterion': task.get_optimization_criterion_display(),
        'criterion_key': task.optimization_criterion,
        'status': task.status,
    }


def _unit_totals(pairs):
    """[(unit, value), ...] -> OrderedDict with numeric floats."""
    out = OrderedDict()
    for unit, value in pairs:
        out[unit or '(без ед.)'] = _f(value) or 0.0
    return out


# --------------------------------------------------------------------------
@login_required
@access.division_required
def dashboard_api(request):
    from apps.assortment.models import AssortmentResultItem
    from apps.nomenclature.models import SKU
    from apps.sales.models import SalesHistory
    from apps.stock.models import StockLevel
    from apps.storage_standards.models import AssortmentStandard

    first_date, last_date = _data_window()
    start, end, _ = _resolve_period(request)
    days = (end - start).days or 1
    snap = _snapshot_date(request, end)

    only_divisions = _csv(request.GET.get('divisions'))
    only_groups = _csv(request.GET.get('groups'))

    # --- dimensions for the filters ----------------------------------------
    sales_all = SalesHistory.objects.filter(date__lte=end)
    divisions_all = sorted(
        {v for v in sales_all.exclude(warehouse__division='')
         .values_list('warehouse__division', flat=True).distinct() if v})
    divisions = ([d for d in divisions_all if d in only_divisions]
                 if only_divisions is not None else list(divisions_all))

    # SKU without a product group exist (28 rows); they belong to "все", not to
    # the filter list - and None would break the sort below.
    groups_all = sorted(
        {v for v in SKU.objects.exclude(product_group__isnull=True)
         .values_list('product_group__name', flat=True).distinct() if v})
    # `not only_groups` would turn an explicit empty selection back into "every
    # group"; None means no filter, [] means nothing ticked.
    groups = ([g for g in groups_all if g in only_groups]
              if only_groups is not None else list(groups_all))

    # Format, collection and theme cut the selection down to a single product
    # line. «Тема» (series) runs to over a thousand values, so it is searched by
    # text rather than listed as checkboxes; the two smaller ones are picked.
    only_collections = _csv(request.GET.get('collections'))
    only_years = _csv(request.GET.get('years'))
    series_q = (request.GET.get('series') or '').strip()
    collections_all = sorted({v for v in SKU.objects.exclude(collection='')
                              .values_list('collection', flat=True).distinct() if v})
    years_all = sorted({v for v in SKU.objects.exclude(collection_year__isnull=True)
                        .values_list('collection_year', flat=True).distinct()},
                       reverse=True)
    product_q = _product_q(only_collections, only_years, series_q)

    # --- base querysets for the chosen window ------------------------------
    sales = (SalesHistory.objects.filter(date__gte=start, date__lte=end)
             .filter(warehouse__division__in=divisions)
             .filter(sku__product_group__name__in=groups)
             .filter(product_q if product_q is not None else Q(pk__gte=1)))
    # Stock figures are balances carried forward, not the rows of one date, so the
    # shared period-level map is built that way too.
    # Two shapes from one pass: scoped by (division, group, sku) for the group
    # breakdowns, and a flat sku_id map for the attention rules and the drill-down.
    carried_scoped = _carried_balance(snap, divisions, groups, product_q)
    stock_by_sku = {sku: v for (_dv, _g, sku), v in carried_scoped.items()}

    # --- per division ------------------------------------------------------
    cards, tasks_by_div = [], {}
    for div in divisions:
        dsales = sales.filter(warehouse__division=div)
        qty_by_unit = _unit_totals(
            dsales.values('sku__unit_of_measure').annotate(q=Sum('quantity')).order_by('-q').values_list('sku__unit_of_measure', 'q'))
        # Stock per unit comes from the carried balance, split by unit so that m2
        # and шт stay apart.
        held = {}
        for (dv, _g, _sku), (q, uom) in carried_scoped.items():
            if dv == div:
                held[uom or '(без ед.)'] = held.get(uom or '(без ед.)', 0.0) + (q or 0.0)
        stock_by_unit = OrderedDict(sorted(held.items(), key=lambda kv: -kv[1]))

        agg = dsales.aggregate(rev=Sum('revenue'), prof=Sum('gross_profit'), qty=Sum('quantity'), n=Count('id'))
        total_qty = sum(qty_by_unit.values())
        total_stock = sum(stock_by_unit.values())
        daily = total_qty / days if total_qty else None
        coverage = (total_stock / daily) if daily else None
        # Definition of record: остаток ÷ средние месячные продажи, read as months of
        # cover. Deliberately not days/coverage - that form is only equal when the
        # sales figure is a single month, and over a twelve-month window it reports a
        # twelfth of the figure.
        turnover = (total_stock / (daily * 30.4)) if daily else None

        task = _pick_task(div, start.isoformat(), end.isoformat())
        tasks_by_div[div] = task
        info = _task_info(task)

        in_matrix = total_skus = is_new = 0
        ss_total = rop_total = max_total = 0.0
        ss_by_unit = OrderedDict()
        mape_avg = None
        if info['standards_ready']:
            std = AssortmentStandard.objects.filter(task=task)
            if only_groups is not None:
                std = std.filter(sku__product_group__name__in=groups)
            total_skus = std.count()
            in_matrix = (AssortmentResultItem.objects
                         .filter(task=task, selected=True)
                         .filter(sku__product_group__name__in=groups).count())
            a = std.aggregate(ss=Sum('safety_stock'), rop=Sum('reorder_point'),
                              mx=Sum('max_stock'), mape=Sum('mape'), n=Count('id'))
            ss_total = _f(a['ss']) or 0.0
            rop_total = _f(a['rop']) or 0.0
            max_total = _f(a['mx']) or 0.0
            is_new = std.filter(is_new=True).count()
            if a['n']:
                mape_avg = (_f(a['mape']) or 0.0) / a['n']
            ss_by_unit = _unit_totals(
                std.exclude(safety_stock=0).values('sku__unit_of_measure')
                .annotate(q=Sum('safety_stock')).values_list('sku__unit_of_measure', 'q'))

        cards.append(OrderedDict([
            ('division', div),
            ('revenue', _f(agg['rev']) or 0.0),
            ('profit', _f(agg['prof']) or 0.0),
            ('sales_rows', agg['n'] or 0),
            ('qty_total', total_qty),
            ('qty_by_unit', qty_by_unit),
            ('stock_total', total_stock),
            ('stock_by_unit', stock_by_unit),
            ('daily_qty', daily),
            ('coverage_days', coverage),
            ('turnover', turnover),
            ('task', info),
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

    # --- stock vs standards, per SKU (needed by the rules and the group grid)


    # --- product groups x divisions ---------------------------------------

    # --- product groups opened up (matrix, ABC, sales, stock, coverage) ----
    group_matrix = _group_matrix_block(sales, carried_scoped, cards, tasks_by_div,
                                       stock_by_sku, groups, days, snap, only_groups)

    # --- divisions -> groups -> months --------------------------------------
    # `stock` is pinned to the period-end snapshot; the monthly breakdown needs
    # every snapshot in the window, so it gets its own queryset.
    # The monthly breakdown keeps the raw rows: carry-forward is applied per month
    # end inside the block, where each month is a separate cutoff.
    stock_range = (StockLevel.objects.filter(date__lte=end)
                   .filter(division__in=divisions)
                   .filter(sku__product_group__name__in=groups)
                   .filter(product_q if product_q is not None else Q(pk__gte=1)))
    group_months = _group_month_block(sales, stock_range, cards, tasks_by_div, groups,
                                      days, end, snap, only_groups, product_q)

    # --- deterministic rules ----------------------------------------------
    alerts = _alerts(sales, stock_by_sku, cards, tasks_by_div, stock_by_sku, snap, only_groups)

    # --- monthly trend ----------------------------------------------------
    trend = {}
    for row in (sales.values('warehouse__division')
                .annotate(month=TruncMonth('date'), revenue=Sum('revenue'), qty=Sum('quantity'))
                .order_by('month')):
        trend.setdefault(row['warehouse__division'], []).append({
            'month': row['month'].strftime('%Y-%m'),
            'revenue': _f(row['revenue']) or 0.0,
            'qty': _f(row['qty']) or 0.0,
        })

    # --- clients ----------------------------------------------------------
    threshold = 0.05
    try:
        raw = request.GET.get('client_share')
        if raw:
            threshold = max(0.005, min(0.50, float(raw)))
    except (TypeError, ValueError):
        pass
    clients = _clients_by_channel(sales, threshold)


    # --- comparison table (one row per division) --------------------------
    return JsonResponse({
        'window': {'start': start.isoformat(), 'end': end.isoformat(),
                   'days': days, 'months': round(days / 30.4)},
        'stock_date': snap.isoformat() if snap else None,
        'data_range': {'first': first_date.isoformat(), 'last': last_date.isoformat()},
        'period_choices': _period_choices(first_date, last_date),
        'divisions_all': divisions_all,
        'divisions': divisions,
        'groups_all': groups_all,
        'groups': groups,
        'collections_all': collections_all,
        'years_all': years_all,
        'series_query': series_q,
        'cards': cards,
        'group_matrix': group_matrix,
        'group_months': group_months,
        'alerts': alerts,
        'trend': trend,
        'clients': clients,
        'client_threshold': threshold,
        'sku_total': SKU.objects.filter(is_active=True).count(),
        'overstock_x': OVERSTOCK_X,
        'understock_x': UNDERSTOCK_X,
        'coverage_ok': list(COVERAGE_OK),
    })


# --------------------------------------------------------------------------
# Product group breakdown: divisions -> groups -> months
def _product_q(collections, years, series_q):
    """Q for the format / collection / theme cut, expressed on the relation.

    Always spelled `sku__...`: StockLevel, SalesHistory and AssortmentStandard all
    reach SKU through the relation, and a queryset that is itself on SKU is
    filtered by passing the related field path explicitly. Spelling it one way
    avoids the "Cannot resolve keyword 'collection'" error entirely.
    """
    q = Q()
    if collections:
        q &= Q(sku__collection__in=collections)
    if years:
        nums = [int(y) for y in years if str(y).isdigit()]
        if nums:
            q &= Q(sku__collection_year__in=nums)
    if series_q:
        q &= Q(sku__series__icontains=series_q)
    return q


def _carried_balance(snap, divisions, groups, product_q=None):


    """Balance per SKU at the cutoff, carrying the last upload forward.

    The warehouse writes a stock row only when a balance changed, so a month with
    no uploads for a SKU means "unchanged", not "zero". Every stock figure in the
    dashboard is therefore:

        balance(sku, T) = stock_quantity of the newest row for that SKU with date <= T

    Without this, 2025-12-31 reports no rows at all and the dashboard shows a
    warehouse as nearly empty while it actually holds ~137k.
    """
    from apps.stock.models import StockLevel

    # No stock loaded at all -> no balance to carry; an empty map is the correct
    # answer (every SKU shows 0), not a crash.
    if snap is None:
        return {}

    qs = StockLevel.objects.filter(date__lte=snap).filter(division__in=divisions)
    if product_q is not None:
        qs = qs.filter(product_q)
    latest = {}
    for sku_id, div, g, uom, q in (qs.values_list('sku_id', 'division',
                                                  'sku__product_group__name',
                                                  'sku__unit_of_measure', 'stock_quantity')
                                   .order_by('sku_id', 'date')):
        if groups is not None and g not in groups:
            continue
        # rows are ordered by sku then date, so the final write for a SKU is the
        # newest upload at or before the cutoff - its balance in force
        latest[(div, g, sku_id)] = (_f(q) or 0.0, uom)
    return latest


# --------------------------------------------------------------------------
# Product group breakdown: divisions -> groups -> months
# --------------------------------------------------------------------------
def _group_month_block(sales, stock, cards, tasks_by_div, groups, days, end, snap,
                       only_groups, product_q=None):
    """Per division, per product group, per month.

    Three levels, because that is how the question is actually asked:

      division (top)  ->  product group  ->  month

    * sales and revenue are shown as the average over the period on the group
      row (average per month, so a 3 and a 24 month window can be compared), and
      as the actual value of each month when the group is expanded;
    * stock is the balance at the end of the period; expanded, it is the balance
      at the end of each month, taken as the last snapshot present in that month;
    * the active assortment is a single number for the whole period - it is the
      current flag in the nomenclature, not a historical state - so it is shown
      only on the group row and left empty on the month rows.

    Coverage = closing stock / average daily sales, where average daily sales is
    period sales / days in the period. On a month row it is that month's sales /
    that month's length, so the two are directly comparable.
    """
    import calendar as _cal
    import datetime

    from apps.assortment.models import AssortmentResultItem
    from apps.nomenclature.models import SKU
    from apps.storage_standards.models import AssortmentStandard

    divs = [c['division'] for c in cards]
    if not divs or not groups:
        return []

    # ---- active assortment: current nomenclature state, one figure ---------
    # The collection / year / series cut applies here too: without it the
    # group's active count stayed frozen while sales and stock already
    # reflected the reader's selection.
    active_by_group = {}
    for g in groups:
        qs = SKU.objects.filter(product_group__name=g, is_active=True)
        if product_q is not None:
            # product_q is built with sku__ prefixes (for StockLevel etc.) —
            # SKU itself has no such relation, so strip the prefix.
            for clause in (product_q.children if product_q is not None else []):
                name = str(next(iter(clause)))
                value = list(clause)[1]
                if name.startswith('sku__'):
                    name = name[len('sku__'):]
                qs = qs.filter(**{name: value})
        active_by_group[g] = qs.count()

    # ---- ABC split of the matrix, per group ---------------------------------
    # Only meaningful on the group row: the matrix is the outcome of one
    # optimisation run, and there is no per-month record of which SKUs it held,
    # so month rows carry no ABC figures.
    matrix_abc = {}
    for div in divs:
        task = tasks_by_div.get(div)
        if not task or not _task_info(task)['standards_ready']:
            continue
        sel_ids = AssortmentResultItem.objects.filter(task=task, selected=True)
        if only_groups is not None:
            sel_ids = sel_ids.filter(sku__product_group__name__in=only_groups)
        sel_ids = sel_ids.values('sku_id')
        for r in (AssortmentStandard.objects.filter(task=task, sku_id__in=sel_ids)
                  .values('sku__product_group__name', 'abc_div')
                  .annotate(n=Count('id'))):
            g = r['sku__product_group__name']
            if not g:
                continue
            b = matrix_abc.setdefault(g, {}).setdefault(div, {'A': 0, 'B': 0, 'C': 0, 'none': 0})
            key = (r['abc_div'] or '').strip().upper() or 'none'
            if key in b:
                b[key] += r['n']

    # ---- active SKUs on stock / in matrix, per group ----------------------
    # "On stock" = active SKU with balance > 0 at period end (carry-forward).
    # "In matrix" = active SKU with selected=True (after manual corrections).
    # Both respect product_q so the filter applies here too.
    active_stock_by_group = {}
    active_matrix_by_group = {}
    for div in divs:
        task = tasks_by_div.get(div)
        for g in groups:
            # Active SKUs in this group, applying product_q
            qs = SKU.objects.filter(product_group__name=g, is_active=True)
            if product_q is not None:
                for clause in product_q.children:
                    name = str(next(iter(clause)))
                    value = list(clause)[1]
                    if name.startswith('sku__'):
                        name = name[len('sku__'):]
                    qs = qs.filter(**{name: value})
            active_skus = set(qs.values_list('id', flat=True))

            # On stock: active SKUs with balance > 0 at period end
            on_stock = 0
            if active_skus:
                stock_qs = (stock.filter(division=div, sku_id__in=active_skus)
                            .filter(sku__product_group__name__in=groups))
                if product_q is not None:
                    stock_qs = stock_qs.filter(product_q)
                # Carry-forward: last row per SKU at or before period end
                latest = {}
                for sid, date, qty in stock_qs.values_list('sku_id', 'date', 'stock_quantity'):
                    if sid not in latest or date > latest[sid][0]:
                        latest[sid] = (date, qty)
                on_stock = sum(1 for (_d, q) in latest.values() if q > 0)

            # In matrix: active SKUs with selected=True
            in_matrix = 0
            if task and active_skus:
                matrix_qs = AssortmentResultItem.objects.filter(
                    task=task, selected=True, sku_id__in=active_skus)
                if product_q is not None:
                    matrix_qs = matrix_qs.filter(product_q)
                in_matrix = matrix_qs.count()

            active_stock_by_group.setdefault(g, {})[div] = on_stock
            active_matrix_by_group.setdefault(g, {})[div] = in_matrix

    # ---- standards per group ----------------------------------------------
    # Safety stock, reorder point, maximum stock and the new-product count for the
    # group. Group level only: these come from one optimisation run, and there is
    # no per-month record of them. Quantities are summed per unit of measure, so a
    # group measured in m2 never adds pieces to it.
    std_by_group = {}
    for div in divs:
        task = tasks_by_div.get(div)
        if not task or not _task_info(task)['standards_ready']:
            continue
        qs = AssortmentStandard.objects.filter(task=task)
        if only_groups is not None:
            qs = qs.filter(sku__product_group__name__in=only_groups)
        # The same collection / year / series cut applies to standards too: without
        # it the group's norms stayed frozen while every other figure above (sales,
        # stock) already reflected the reader's selection.
        if product_q is not None:
            qs = qs.filter(product_q)
        for r in (qs.values('sku__product_group__name', 'sku__unit_of_measure')
                  .annotate(ss=Sum('safety_stock'), rop=Sum('reorder_point'),
                            mx=Sum('max_stock'), new=Count('id', filter=Q(is_new=True)),
                            n=Count('id'))):
            g = r['sku__product_group__name']
            if not g:
                continue
            cell = std_by_group.setdefault(g, {}).setdefault(div, {
                'ss': {}, 'rop': {}, 'mx': {}, 'new': 0, 'n': 0})
            u = r['sku__unit_of_measure'] or '(без ед.)'
            for key, col in (('ss', 'ss'), ('rop', 'rop'), ('mx', 'mx')):
                cell[key][u] = cell[key].get(u, 0.0) + (_f(r[col]) or 0.0)
            cell['new'] += r['new']
            cell['n'] += r['n']

    # ---- stock held by new products, per group and unit -------------------
    # The group row carries the new-product count; here is the balance those
    # positions hold, so the reader can see whether the new arrivals are a
    # rounding error on the shelf or a real investment. The new flags live on
    # AssortmentStandard, so collect the new SKU ids per task and then measure
    # the carried balance at each month end for those SKUs only.
    new_sku_ids = {}
    for div in divs:
        task = tasks_by_div.get(div)
        if not task or not _task_info(task)['standards_ready']:
            continue
        qs = AssortmentStandard.objects.filter(task=task, is_new=True)
        if product_q is not None:
            qs = qs.filter(product_q)
        ids = set(qs.values_list('sku_id', flat=True))
        if ids:
            new_sku_ids[div] = ids

    # ---- monthly sales -----------------------------------------------------
    monthly_sales = {}
    rows = (sales.values('warehouse__division', 'sku__product_group__name')
            .annotate(month=TruncMonth('date'),
                      qty=Sum('quantity'), rev=Sum('revenue'), prof=Sum('gross_profit'))
            .order_by('month'))
    for r in rows:
        g = r['sku__product_group__name']
        if not g:
            continue
        key = (r['warehouse__division'], g)
        b = monthly_sales.setdefault(key, {})
        b[r['month'].strftime('%Y-%m')] = {
            'qty': _f(r['qty']) or 0.0, 'rev': _f(r['rev']) or 0.0,
            'prof': _f(r['prof']) or 0.0,
        }

    # Months present in the window, newest first - the order the report is read in.
    months_all = sorted({m for b in monthly_sales.values() for m in b}, reverse=True)

    # ---- stock at the end of each month, carried forward --------------------
    # The warehouse exports a row only when something changed. A SKU with no
    # upload on the last day of the month is NOT at zero - its balance is the
    # last value that was ever loaded, and that balance holds until the next
    # upload. Reading only the rows of the last day therefore reported a
    # warehouse as nearly empty (2025-12-31 has no rows at all; 2026-05-31 has
    # two) while it actually held ~140k.
    #
    # So for every month end: take the last value per SKU on or before that day.
    # The date shown next to the figure is the oldest upload still in force, so a
    # balance built from stale rows is visible rather than silently trusted.
    month_ends = []
    if months_all:
        for m in months_all:
            y, mo = int(m[:4]), int(m[5:7])
            month_ends.append((m, datetime.date(y, mo, _cal.monthrange(y, mo)[1])))

    # ---- stock held by new products, per group, per month -----------------
    # Group row: period-end balance (last month). Month rows: that month's
    # balance + SKU count. Uses the same carry-forward as the main stock column:
    # for each SKU take the last uploaded row on or before the month end.
    new_stock_by_group = {}
    for div in divs:
        if div not in new_sku_ids:
            continue
        qs = (stock.filter(division=div,
                           sku_id__in=new_sku_ids[div])
              .filter(sku__product_group__name__in=groups))
        if product_q is not None:
            qs = qs.filter(product_q)
        # Collect rows per (group, unit, sku) for carry-forward
        sku_rows = {}
        for r in qs.values('sku__product_group__name', 'sku__unit_of_measure',
                           'sku_id', 'date', 'stock_quantity'):
            g = r['sku__product_group__name']
            if not g:
                continue
            key = (g, r['sku__unit_of_measure'] or '(без ед.)', r['sku_id'])
            sku_rows.setdefault(key, []).append((r['date'], r['stock_quantity']))
        for m_key, eom in month_ends:
            for (g, u, _sid), rows in sku_rows.items():
                hit = None
                for d, q in sorted(rows):
                    if d <= eom:
                        hit = (d, q)
                    else:
                        break
                if hit is None:
                    continue
                cell = new_stock_by_group.setdefault(g, {}).setdefault(div, {})
                cell.setdefault(u, {})
                if m_key not in cell[u]:
                    cell[u][m_key] = {'qty': 0.0, 'n': 0}
                cell[u][m_key]['qty'] += _f(hit[1]) or 0.0
                cell[u][m_key]['n'] += 1

    # Keep every row, then answer "balance at date D" by taking the newest row
    # with date <= D per SKU.
    #
    # Keeping only the globally-latest row per SKU does not work: 974 SKUs were
    # re-uploaded on 2026-06-30, and that single row would replace their May
    # balance, so a query for 2026-05-31 would find nothing and report zero.
    rows_by_sku = {}
    for r in (stock.values_list('division', 'sku__product_group__name',
                                'sku_id', 'date', 'stock_quantity')
              .order_by('sku_id', 'date')):
        g = r[1]
        if not g:
            continue
        rows_by_sku.setdefault((r[0], g, r[2]), []).append((r[3], r[4]))

    def _balance_on(when):
        """Balance per division and group at `when`, carrying the last upload forward.

        Reports how stale that balance is: the median and the worst lag of the
        uploads still in force. A group whose oldest carried row is a year old is
        not a measured balance, and the caller marks it.
        """
        out = {}
        for (div, g, _sku), rows in rows_by_sku.items():
            # rows are date-ordered, so the answer is the last one at or before D
            hit = None
            for d, q in rows:
                if d <= when:
                    hit = (d, q)
                else:
                    break
            if hit is None:
                continue
            cell = out.setdefault((div, g), {'qty': 0.0, 'lags': [], 'n': 0})
            cell['qty'] += _f(hit[1]) or 0.0
            cell['lags'].append((when - hit[0]).days)
            cell['n'] += 1
        for cell in out.values():
            lags = sorted(cell['lags'])
            n = len(lags)
            cell['median_lag'] = lags[n // 2] if n else 0
            cell['max_lag'] = lags[-1] if n else 0
            del cell['lags']
        return out

    monthly_stock = {}
    for m, eom in month_ends:
        for (div, g), cell in _balance_on(eom).items():
            monthly_stock.setdefault((div, g), {})[m] = {
                'qty': cell['qty'],
                'date': eom.isoformat(),
                'sku_count': cell['n'],
                'median_lag': cell['median_lag'],
                'max_lag': cell['max_lag'],
            }

    # ---- assemble ----------------------------------------------------------
    out = []
    for div in divs:
        grows = []
        for g in groups:
            sm = monthly_sales.get((div, g), {})
            km = monthly_stock.get((div, g), {})
            months = []
            for m in months_all:
                s = sm.get(m)
                k = km.get(m)
                y, mo = int(m[:4]), int(m[5:7])
                import calendar as _cal
                mdays = _cal.monthrange(y, mo)[1]
                qty = s['qty'] if s else None
                rev = s['rev'] if s else None
                stk = k['qty'] if k else None
                months.append(OrderedDict([
                    ('month', m),
                    ('sales_qty', qty),
                    ('sales_revenue', rev),
                    ('sales_profit', s['prof'] if s else None),
                    ('stock_qty', stk),
                    ('stock_date', k['date'] if k else None),
                    # Flag on the median lag, not the worst one: with ~1200 SKUs a
                    # single dormant article would otherwise mark the whole group.
                    # Past ~90 days the typical balance in force is no longer a
                    # measurement of the month end, only of the last upload.
                    ('stock_stale', bool(k) and (k.get('median_lag') or 0) > 90),
                    ('stock_sku_count', k.get('sku_count') if k else None),
                    ('stock_median_lag', k.get('median_lag') if k else None),
                    ('days', mdays),
                    # Daily rate of THIS month, kept for reference. Coverage below
                    # does not use it - see avg_daily_period.
                    ('daily_qty', (qty / mdays) if qty else None),
                    # No stock snapshot that month -> no coverage
                    ('coverage_days', None),
                ]))
            # period totals / averages for the group row
            tot_qty = sum(x['qty'] or 0.0 for x in sm.values())
            tot_rev = sum(x['rev'] or 0.0 for x in sm.values())
            tot_prof = sum(x['prof'] or 0.0 for x in sm.values())
            n_months = len([x for x in sm.values()])
            last_m = max(km) if km else None
            end_stock = km[last_m]['qty'] if last_m else None
            # Coverage is always measured against one rate: sales over the whole
            # period divided by the days in it. Using each month's own sales would
            # make a seasonal month look like a stock crisis (December sells a
            # third of a normal month) and the month rows would not add up to the
            # group row. One denominator, so every row means the same thing:
            # "how many days of normal trading does this balance cover".
            avg_daily_period = (tot_qty / days) if tot_qty else None
            for mrow in months:
                mrow['coverage_days'] = (
                    mrow['stock_qty'] / avg_daily_period
                    if (avg_daily_period and mrow['stock_qty'] is not None) else None)

            grows.append(OrderedDict([
                ('group', g),
                ('units', list(sales.filter(warehouse__division=div, sku__product_group__name=g)
                               .exclude(sku__unit_of_measure='')
                               .values_list('sku__unit_of_measure', flat=True).distinct())),
                ('active_skus', active_by_group.get(g)),
                ('active_stock', active_stock_by_group.get(g, {}).get(div, 0)),
                ('active_matrix', active_matrix_by_group.get(g, {}).get(div, 0)),
                ('matrix_abc', matrix_abc.get(g, {}).get(div)),
                ('safety_stock', std_by_group.get(g, {}).get(div)),
                ('new_stock', new_stock_by_group.get(g, {}).get(div, {})),
                ('last_month', months_all[0] if months_all else None),
                ('new_count', std_by_group.get(g, {}).get(div, {}).get('new', 0)),
                ('sku_count', std_by_group.get(g, {}).get(div, {}).get('n', 0)),
                ('sales_qty_total', tot_qty),
                ('sales_revenue_total', tot_rev),
                ('sales_profit_total', tot_prof),
                ('sales_qty_avg_month', (tot_qty / n_months) if n_months else None),
                ('sales_revenue_avg_month', (tot_rev / n_months) if n_months else None),
                ('months_with_sales', n_months),
                ('stock_end', end_stock),
                ('stock_end_date', km[last_m]['date'] if last_m else None),
                ('avg_daily_period', avg_daily_period),
                ('coverage_days', (end_stock / avg_daily_period)
                 if (avg_daily_period and end_stock is not None) else None),
                ('months', months),
            ]))
        grows.sort(key=lambda r: -(r['sales_qty_total'] or 0))
        out.append(OrderedDict([
            ('division', div),
            ('active_skus_total', sum(active_by_group.get(g, 0) for g in groups)),
            ('groups', grows),
        ]))
    return out


# --------------------------------------------------------------------------
# Product group deep-dive
# --------------------------------------------------------------------------
def _group_matrix_block(sales, stock, cards, tasks_by_div, stock_by_sku, groups,
                        days, snap, only_groups):
    """One row per product group, with the assortment matrix opened up.

    The headline matrix share ("65% of the assortment is covered") says too
    little on its own: it hides that one group may be fully covered while another
    sits at 20%. Everything here is per group:

      * total SKU in the group, split into "in the matrix" (selected=True),
        "proposed by the algorithm" (auto_selected=True), and the difference
        between them - the hand-made corrections;
      * the same counts split by ABC class;
      * sales over the period and the stock on the last day, in natural units;
      * coverage in days = closing stock / average daily sales of that group.

    "Average daily sales" is total sales / days in the period, which is the only
    definition that stays comparable between a 3 and a 24 month window.

    Coverage only means something when stock and sales share a unit. Almost every
    group does; «Обои» and «Прочее» carry a few stray SKUs in another unit, so
    the units are reported and a group that mixes them is marked, rather than
    having its coverage silently add m2 to шт.
    """
    from apps.assortment.models import AssortmentResultItem
    from apps.nomenclature.models import SKU
    from apps.storage_standards.models import AssortmentStandard

    divs = [c['division'] for c in cards]
    if not divs or not groups:
        return []

    # ---- SKU counts per group (matrix / auto / hand corrections) ---------
    matrix_rows = {}
    for div in divs:
        task = tasks_by_div.get(div)
        if not task or not _task_info(task)['standards_ready']:
            continue
        ri = AssortmentResultItem.objects.filter(task=task)
        if only_groups is not None:
            ri = ri.filter(sku__product_group__name__in=only_groups)
        rows = (ri.values('sku__product_group__name')
                   .annotate(total=Count('id'),
                             auto=Count('id', filter=Q(auto_selected=True)),
                             sel=Count('id', filter=Q(selected=True))))
        for r in rows:
            g = r['sku__product_group__name']
            if not g:
                continue
            cell = matrix_rows.setdefault(g, {})
            # result_items holds every SKU the task examined, including those that
            # ended up with no standard (no sales history) - that is the "total"
            # the matrix share is a percentage of.
            cell[div] = {'total': r['total'], 'auto': r['auto'], 'sel': r['sel'],
                         'added': r['sel'] - r['auto'], 'removed': r['auto'] - r['sel']}

    # ---- ABC split of the matrix, per group ------------------------------
    abc_rows = {}
    for div in divs:
        task = tasks_by_div.get(div)
        if not task or not _task_info(task)['standards_ready']:
            continue
        # values('sku_id') gives plain ids - passing the queryset itself would be
        # read as a SKU queryset by the relation check.
        sel_ids = AssortmentResultItem.objects.filter(task=task, selected=True)
        if only_groups is not None:
            sel_ids = sel_ids.filter(sku__product_group__name__in=only_groups)
        sel_ids = sel_ids.values('sku_id')
        rows = (AssortmentStandard.objects.filter(task=task, sku_id__in=sel_ids)
                .values('sku__product_group__name', 'abc_div')
                .annotate(n=Count('id')))
        for r in rows:
            g = r['sku__product_group__name']
            if not g:
                continue
            cell = abc_rows.setdefault(g, {})
            bucket = cell.setdefault(div, {'A': 0, 'B': 0, 'C': 0, 'none': 0})
            key = (r['abc_div'] or '').strip().upper() or 'none'
            if key in bucket:
                bucket[key] += r['n']

    # ---- sales, stock and coverage per group -----------------------------
    rows_out = []
    for g in groups:
        gs = sales.filter(sku__product_group__name=g)
        sales_qty = _f(gs.aggregate(q=Sum('quantity'))['q']) or 0.0
        sales_rev = _f(gs.aggregate(r=Sum('revenue'))['r']) or 0.0
        sales_prof = _f(gs.aggregate(p=Sum('gross_profit'))['p']) or 0.0
        held = [q for (_dv, gg, _sku), (q, _u) in stock.items() if gg == g]
        stock_qty = sum(held)

        unit_list = list(gs.exclude(sku__unit_of_measure='')
                         .values_list('sku__unit_of_measure', flat=True).distinct())
        if not unit_list:
            unit_list = sorted({u for (_dv, gg, _sku), (_q, u) in stock.items()
                                if gg == g and u})
        mixed = len(unit_list) > 1

        daily = (sales_qty / days) if sales_qty else None
        coverage = (stock_qty / daily) if daily else None

        # Distinct SKUs in the group across all divisions. Adding up the
        # per-division totals would count an SKU once per division that carries
        # it - «Декорация» would read 4099 instead of ~2300.
        unique_skus = SKU.objects.filter(product_group__name=g).count()

        per_div = {}
        for div in divs:
            m = (matrix_rows.get(g) or {}).get(div)
            a = (abc_rows.get(g) or {}).get(div) or {'A': 0, 'B': 0, 'C': 0, 'none': 0}
            per_div[div] = {
                'total': m['total'] if m else None,
                'auto': m['auto'] if m else None,
                'sel': m['sel'] if m else None,
                'added': m['added'] if m else None,
                'removed': m['removed'] if m else None,
                'share': (m['sel'] / m['total']) if (m and m['total']) else None,
                'abc': {'A': a['A'], 'B': a['B'], 'C': a['C'], 'none': a['none']},
                'abc_total': a['A'] + a['B'] + a['C'] + a['none'],
            }

        rows_out.append(OrderedDict([
            ('group', g),
            ('unique_skus', unique_skus),
            ('units', unit_list),
            ('mixed_units', mixed),
            ('sales_qty', sales_qty),
            ('sales_revenue', sales_rev),
            ('sales_profit', sales_prof),
            ('stock_qty', stock_qty),
            ('daily_qty', daily),
            ('coverage_days', coverage),
            ('per_division', per_div),
        ]))

    rows_out.sort(key=lambda r: -sum(
        (v['sel'] or 0) for v in r['per_division'].values()))
    return rows_out


def _alerts(sales, stock, cards, tasks_by_div, stock_by_sku, snap, only_groups):
    """Deterministic checks. No model involved - each item is a plain count."""
    from apps.storage_standards.models import AssortmentStandard

    items = []

    # 1) standards not calculated / no document at all
    no_std = [c['division'] for c in cards
              if not (c['task'] or {}).get('standards_ready')]
    if no_std:
        items.append({
            'code': 'no_standards', 'level': 'info',
            'title': 'Нет рассчитанных нормативов',
            'detail': f'{len(no_std)} подр.: ' + ', '.join(no_std),
            'divisions': no_std, 'count': len(no_std),
        })

    # 2) stock coverage outside the healthy band
    lo, hi = COVERAGE_OK
    cov = [c for c in cards if c['coverage_days'] is not None]
    over = sorted([c for c in cov if c['coverage_days'] > hi], key=lambda c: -c['coverage_days'])
    under = sorted([c for c in cov if c['coverage_days'] < lo], key=lambda c: c['coverage_days'])
    if over:
        items.append({
            'code': 'high_coverage', 'level': 'warn',
            'title': f'Избыточный запас (покрытие > {hi} дн)',
            'detail': ', '.join(f"{c['division']}: {round(c['coverage_days'])} дн" for c in over),
            'divisions': [c['division'] for c in over], 'count': len(over),
        })
    # 'high_coverage'/'low_coverage' are division-level checks with no SKU list
    # behind them; they carry 'divisions' so the client can rely on the shape.
    if under:
        items.append({
            'code': 'low_coverage', 'level': 'danger',
            'title': f'Риск недозапаса (покрытие < {lo} дн)',
            'detail': ', '.join(f"{c['division']}: {round(c['coverage_days'])} дн" for c in under),
            'divisions': [c['division'] for c in under], 'count': len(under),
        })

    # 3) SKU-level rules, per division, straight from the database
    over_ss = under_ss = zero_ss = dead = no_stock = 0
    per_div = {}
    for div in [c['division'] for c in cards]:
        task = tasks_by_div.get(div)
        if not task or not _task_info(task)['standards_ready']:
            continue
        std = AssortmentStandard.objects.filter(task=task)
        if only_groups is not None:
            std = std.filter(sku__product_group__name__in=only_groups)
        rows = list(std.values_list('sku_id', 'safety_stock', 'forecast_model'))
        d = {'over': 0, 'under': 0, 'zero': 0}
        for sku_id, ss, model in rows:
            ss = _f(ss) or 0.0
            st = stock_by_sku.get(sku_id, (0.0, None))[0]
            if ss > 0 and st > OVERSTOCK_X * ss:
                d['over'] += 1
            elif ss > 0 and st < UNDERSTOCK_X * ss:
                d['under'] += 1
            elif ss == 0 and model not in ('нет данных', '-', None):
                d['zero'] += 1
        per_div[div] = d
        over_ss += d['over']
        under_ss += d['under']
        zero_ss += d['zero']

    # 4) dead stock: stock on hand, no sales in the period
    if snap and stock_by_sku:
        sold = set(sales.values_list('sku_id', flat=True))
        dead = sum(1 for sku_id, (q, _u) in stock_by_sku.items()
                   if q > 0 and sku_id not in sold)

    # 5) in the matrix but physically out of stock
    from apps.assortment.models import AssortmentResultItem
    for div in [c['division'] for c in cards]:
        task = tasks_by_div.get(div)
        if not task:
            continue
        sel = AssortmentResultItem.objects.filter(task=task, selected=True)
        if only_groups is not None:
            sel = sel.filter(sku__product_group__name__in=only_groups)
        no_stock += sum(1 for sku_id in sel.values_list('sku_id', flat=True)
                        if stock_by_sku.get(sku_id, (0.0, None))[0] <= 0)

    def add(code, level, title, count, detail='', divisions=None):
        """Every rule returns the same shape.

        The drill-down needs a division to open, so 'divisions' is always present
        (empty when the rule spans all of them) - a missing key here silently
        breaks the click handler and blanks the whole page.
        """
        if count:
            items.append({'code': code, 'level': level, 'title': title,
                          'count': count, 'detail': detail,
                          'divisions': divisions or []})

    add('overstock', 'warn',
        f'Перезапас: остаток > {OVERSTOCK_X:g}× страхового запаса', over_ss,
        '; '.join(f"{d}: {v['over']}" for d, v in per_div.items() if v['over']),
        [d for d, v in per_div.items() if v['over']])
    add('understock', 'danger',
        f'Недозапас: остаток < {UNDERSTOCK_X:g}× страхового запаса', under_ss,
        '; '.join(f"{d}: {v['under']}" for d, v in per_div.items() if v['under']),
        [d for d, v in per_div.items() if v['under']])
    add('zero_ss', 'info',
        'Нулевой страховой запас у SKU с прогнозом', zero_ss,
        '; '.join(f"{d}: {v['zero']}" for d, v in per_div.items() if v['zero']),
        [d for d, v in per_div.items() if v['zero']])
    add('dead_stock', 'warn',
        'Мёртвый запас: есть остаток, нет продаж за период', dead,
        '', [c['division'] for c in cards])
    add('no_stock', 'danger',
        'SKU в матрице, но остатка нет', no_stock,
        '', [d for d in [c['division'] for c in cards] if per_div.get(d)])

    return items


def _clients_by_channel(sales, threshold):
    """Per channel: clients above the share threshold, plus an 'others' bucket.

    The 'others' row matters: without it a channel with two big clients looks as
    if those two were the whole channel.
    """
    totals, variants = {}, {}
    for name, rev in sales.values('channel').annotate(rev=Sum('revenue')).values_list('channel', 'rev'):
        key = merge_channel(name)
        totals[key] = totals.get(key, 0.0) + (_f(rev) or 0.0)
        variants.setdefault(key, set()).add(name or '')

    blocks = []
    biggest = max(totals.values()) if totals else 0.0
    for key, ch_rev in sorted(totals.items(), key=lambda kv: -kv[1]):
        # Skip channels with no real business behind them (an empty name or a
        # rounding error's worth of sales would only add noise rows).
        if ch_rev <= 0 or ch_rev < 0.002 * biggest:
            continue
        raw = [v for v in variants[key] if v]
        base = sales.filter(channel__in=raw) if raw else sales.none()

        agg = (base.values('client_code')
               .annotate(revenue=Sum('revenue'), profit=Sum('gross_profit'),
                         qty=Sum('quantity'))
               .order_by('-revenue'))
        kept, o_rev, o_qty, o_prof = [], 0.0, 0.0, 0.0
        for row in agg.iterator():
            rev = _f(row['revenue']) or 0.0
            if rev > threshold * ch_rev:
                kept.append({'client': row['client_code'] or '(без кода)',
                             'channel': key, 'revenue': rev,
                             'profit': _f(row['profit']) or 0.0,
                             'qty': _f(row['qty']) or 0.0,
                             'share': rev / ch_rev})
            else:
                o_rev += rev
                o_qty += _f(row['qty']) or 0.0
                o_prof += _f(row['profit']) or 0.0
        blocks.append({
            'channel': key,
            'channel_variants': sorted(v for v in variants[key] if v),
            'channel_revenue': ch_rev,
            'threshold': threshold,
            'clients': kept,
            'others': {'revenue': o_rev, 'qty': o_qty, 'profit': o_prof,
                       'share': (o_rev / ch_rev) if ch_rev else None},
        })
    return blocks


# --------------------------------------------------------------------------
# One division in detail: daily chart, standards, clients, SKU list
# --------------------------------------------------------------------------
def _active_flags(qs):
    """sku_id -> is_active, read from the same queryset the balances come from."""
    return dict(qs.values_list('sku_id', 'sku__is_active').distinct())


def _division_series(start, end, division, groups, snap, product_q=None, channel_q=None):
    """Daily sales, revenue and the stock balance for one division.

    How the balance is built
    ------------------------
    The warehouse exports a row only when something changed, so a day with no
    upload is not a zero - the previous balances are still in force. The balance
    on any date is therefore

        balance(sku, T) = the newest value uploaded for that SKU with date <= T

    Carried forward per SKU and per unit of measure: m2, pieces and rolls are
    three numbers, and adding them produced a stock of 8.4 million against a real
    191k.

    A jump at the end of the period is a property of the export, not of the
    warehouse. 2026-06-30 carries 4305 SKUs where an ordinary day carries 170-480:
    that day is a full export while the others report only what moved. Carrying
    balances handles it correctly - the quiet days hold the last known value and
    the full export replaces it - but the days before it are lower than reality
    because receipts that happened between two uploads were never reported. The
    chart marks such days with "low confidence" rather than presenting a flat
    line as if it were measured.

    Sales stay on the days they happened, since they are events.
    """
    import datetime as _dt

    from apps.sales.models import SalesHistory
    from apps.stock.models import StockLevel

    sales = (SalesHistory.objects.filter(date__gte=start, date__lte=end,
                                         warehouse__division=division)
             .filter(product_q if product_q is not None else Q(pk__gte=1))
             .filter(channel_q if channel_q is not None else Q(pk__gte=1)))
    if groups is not None:
        sales = sales.filter(sku__product_group__name__in=groups)

    per_day = {}
    for r in (sales.values('date', 'sku__unit_of_measure')
              .annotate(qty=Sum('quantity'), rev=Sum('revenue'))
              .order_by('date')):
        cell = per_day.setdefault(r['date'], {'qty': 0.0, 'rev': 0.0, 'by_unit': {}})
        q = _f(r['qty']) or 0.0
        cell['qty'] += q
        cell['rev'] += _f(r['rev']) or 0.0
        u = r['sku__unit_of_measure'] or '(без ед.)'
        cell['by_unit'][u] = cell['by_unit'].get(u, 0.0) + q

    # Stock carries no channel - it is a balance. The channel filter therefore
    # cannot narrow it, and the coverage has to say so: dividing an all-channel
    # balance by one channel's sales reported 420 days of cover for DIY.
    if snap is None:
        # No stock in the database at all: there is nothing to plot. Returning
        # empty series keeps the division screen usable instead of raising
        # "Cannot use None as a query value". The normal path returns
        # `sorted(units)` (a list) because callers JSON-encode this.
        return [], []
    stock_qs = (StockLevel.objects.filter(date__lte=snap, division=division)
                .filter(product_q if product_q is not None else Q(pk__gte=1)))
    if groups is not None:
        stock_qs = stock_qs.filter(sku__product_group__name__in=groups)

    # How many SKUs an ordinary export carries, to recognise a full one.
    day_sizes = {r['date']: r['n'] for r in
                 stock_qs.values('date').annotate(n=Count('sku_id', distinct=True))}
    if day_sizes:
        ordered = sorted(day_sizes.values())
        typical = ordered[len(ordered) // 2] or 1
    else:
        typical = 1
    full_day_threshold = typical * 2.5

    rows = {}
    units = set()
    # is_active is read alongside: the balance is split so the chart can show the
    # part of the stock that belongs to the active assortment apart from the part
    # sitting in positions the nomenclature has since closed.
    active_flags = _active_flags(stock_qs)
    for sku_id, g, uom, q, d in (stock_qs.values_list('sku_id', 'sku__product_group__name',
                                                       'sku__unit_of_measure',
                                                       'stock_quantity', 'date')
                                 .order_by('sku_id', 'date')):
        if groups is not None and g not in groups:
            continue
        rows.setdefault((sku_id, uom or '(без ед.)'), []).append((d, _f(q) or 0.0))
        if uom:
            units.add(uom)

    total = {}
    total_active = {}
    held = {}
    for key, lst in rows.items():
        opening = None
        for d, q in lst:
            if d < start:
                opening = q          # last value before the window
            else:
                break
        if opening is not None:
            held[key] = opening
            u = key[1]
            total[u] = total.get(u, 0.0) + opening
            if active_flags.get(key[0]):
                total_active[u] = total_active.get(u, 0.0) + opening

    uploads_per_day = {}
    for key, lst in rows.items():
        for d, q in lst:
            if d < start:
                continue
            if d > end:
                break
            uploads_per_day.setdefault(d, []).append((key, q))

    # A day that reports barely anything leaves most balances stale, so the figure
    # for that day is carried but flagged.
    covered = sum(1 for k, v in held.items() if v)

    out, day = [], start
    while day <= end:
        todays = uploads_per_day.get(day, ())
        for key, q in todays:
            u = key[1]
            prev = held.get(key, 0.0)
            total[u] = total.get(u, 0.0) + q - prev
            if active_flags.get(key[0]):
                total_active[u] = total_active.get(u, 0.0) + q - prev
            held[key] = q
        s = per_day.get(day) or {'qty': 0.0, 'rev': 0.0, 'by_unit': {}}
        reported = len({k for k, _q in todays})
        stale = len(held) - reported
        out.append(OrderedDict([
            ('date', day.isoformat()),
            ('sales_qty', s['qty']),
            ('sales_qty_by_unit', s['by_unit']),
            ('sales_revenue', s['rev']),
            # one entry per unit; a single number would be meaningless as soon as a
            # division trades m2 together with pieces
            ('stock_by_unit', dict(total)),
            # the same balance split by whether the article is still in the active
            # assortment - closed lines keep taking up space and the chart should
            # show them apart from the stock the business actually plans on
            ('stock_active_by_unit', dict(total_active)),
            ('stock_inactive_by_unit', {u: round(total.get(u, 0.0) - total_active.get(u, 0.0), 4)
                                        for u in total}),
            ('uploads', reported),
            ('skus_total', len(held)),
            # most balances on this day are older than a week, so the line is
            # carried rather than measured - the chart says so
            ('partial', reported > 0 and (len(held) - reported) > len(held) * 0.7),
            ('full_export', day_sizes.get(day, 0) >= full_day_threshold),
        ]))
        day += timedelta(days=1)
    return out, sorted(units)


def _monthly_standards(division, months, only_groups, product_q=None):
    """Safety stock, reorder point and maximum stock for each month of the window.

    A month carries a value only when a calculation's period ENDS in it. There is no
    month-by-month record inside one run - the standards table holds a single
    safety_stock / reorder_point / max_stock per article with no month attached - so
    each run speaks for exactly one month, the one it concludes. Балт и СПб therefore
    has three months of standards (2026-04, 05, 06) and Екатеринбург four (2026-03
    .. 06); every other month comes back empty and the chart draws a gap.

    Spreading a run across the twelve months of its window used to look reasonable
    and was wrong: it gave months a figure that was calculated for a different period,
    and the reader could not reconcile March 2026 showing a value in July 2025.

    The same product filters the rest of the tab applies - collection, collection year
    and theme - narrow these totals too, so the lines answer the question the reader is
    actually asking on the chart in front of them.

    On the overview tab this is not called: there the standards of the one chosen
    document are shown in the group table.
    """
    from apps.assortment.models import AssortmentTask
    from apps.storage_standards.models import AssortmentStandard

    import calendar as _cal

    # Runs that actually produced standards, newest first within the same period.
    runs = []
    for task in AssortmentTask.objects.filter(division=division).order_by('-id'):
        p = task.params or {}
        frm, to = p.get('date_from'), p.get('date_to')
        if not frm or not to:
            continue
        # A run that produced rows but no standards at all (an interrupted or
        # abandoned calculation, e.g. task 68 with 4342 rows and zero standards)
        # covers no month: including it would replace real standards with zeros.
        if not AssortmentStandard.objects.filter(task=task).exclude(safety_stock=0).exists():
            continue
        runs.append({'id': task.id, 'from': str(frm)[:10], 'to': str(to)[:10],
                     'criterion': task.optimization_criterion})

    def _covering(month):
        """Which run represents this month.

        The runs overlap almost completely - Балт и СПб has 61 (2025-05..2026-04),
        60 (2025-06..2026-05) and 58 (2025-07..2026-06), all twelve-month windows
        shifted by a month - so nearly every month is covered by all three and the
        totals genuinely differ between them (Гранит alone: 65844 / 68967 / 66469).

        They are twelve-month windows shifted a month apart, each one the reading of
        its own period. Choosing by id, by date created, or by latest period end all
        collapse to the same run for every month - that is the flat line.

        A month reads from the window that reaches farthest back while still covering
        it, so consecutive months step through the available calculations.
        """
        # A run produces ONE set of standards for its whole period: there is no
        # month-by-month history inside a calculation, and AssortmentStandard stores
        # a single safety_stock / reorder_point / max_stock per article with no month
        # attached. So the only month a run may be drawn at is the month its period
        # ENDS in - the point the standards describe.
        #
        # Spreading one run's figure across all twelve months of its window was
        # invention, and it is what the reader caught: Екатеринбург showed March 2026
        # values back through July 2025. With this rule each run contributes exactly
        # one month, so Балт и СПб has three and Екатеринбург four (2026-03 .. 06),
        # every one of them at a different level, and everything else is empty.
        hit = [r for r in runs if r['to'][:7] == month]
        if hit:
            return max(hit, key=lambda r: r['id'])
        return None

    cache = {}
    out = []
    for month in months:
        y, mo = int(month[:4]), int(month[5:7])
        run = _covering(month)
        row = {'month': month, 'days': _cal.monthrange(y, mo)[1],
               'has_run': run is not None, 'run_id': run['id'] if run else None,
               'criterion': run['criterion'] if run else None,
               'safety_stock': {}, 'reorder_point': {}, 'max_stock': {}}
        if run:
            if run['id'] not in cache:
                qs = AssortmentStandard.objects.filter(task_id=run['id'])
                if only_groups is not None:
                    qs = qs.filter(sku__product_group__name__in=only_groups)
                # The standards lines follow the same cut as everything else on the
                # tab. Without this they kept showing the whole division while the
                # chart was filtered to one collection year - a line that visibly
                # ignored the selection the reader had just made.
                if product_q is not None:
                    for clause in (product_q.children if product_q.__class__.__name__ == 'Q'
                                   and not product_q.negated else [product_q]):
                        qs = qs.filter(clause)
                sums = {'ss': {}, 'rop': {}, 'mx': {}}
                for r in (qs.values('sku__unit_of_measure')
                          .annotate(ss=Sum('safety_stock'), rop=Sum('reorder_point'),
                                    mx=Sum('max_stock'))):
                    u = r['sku__unit_of_measure'] or '(без ед.)'
                    sums['ss'][u] = _f(r['ss']) or 0.0
                    sums['rop'][u] = _f(r['rop']) or 0.0
                    sums['mx'][u] = _f(r['mx']) or 0.0
                cache[run['id']] = sums
            sums = cache[run['id']]
            row['safety_stock'] = sums['ss']
            row['reorder_point'] = sums['rop']
            row['max_stock'] = sums['mx']
        out.append(row)
    return out


def _group_table(rows, primary_unit, days, window_end):
    """The headline figures of the division tab, broken down by product group.

    Replaces the row of KPI tiles with something that reads the same way as the rest
    of the dashboard: the same measures, one row per nomenclature group, clickable
    to narrow the article list to that group.

    Turnover per group follows the chart and the article list - stock divided by the
    sales it carried. Where a group trades in more than one unit the row is marked
    mixed and only its own unit is totalled, because adding m2 to pieces produces a
    number with no meaning.
    """
    groups = OrderedDict()
    for r in rows:
        g = r.get('group') or '(без группы)'
        b = groups.setdefault(g, {
            'name': g, 'units': set(), 'sku_total': 0, 'sku_active': 0,
            'sales_qty': 0.0, 'sales_revenue': 0.0, 'stock': 0.0,
            'stock_active': 0.0, 'safety_stock': 0.0, 'max_stock': 0.0,
            'has_standards': False, 'in_matrix': 0, 'is_new': 0,
        })
        b['sku_total'] += 1
        b['in_matrix'] += 1 if r.get('in_matrix') else 0
        b['is_new'] += 1 if r.get('is_new') else 0
        if r.get('is_active'):
            b['sku_active'] += 1
        if r.get('has_standards'):
            b['has_standards'] = True
        u = r.get('uom') or ''
        if u:
            b['units'].add(u)
        b['sales_qty'] += _f(r.get('sales_qty')) or 0.0
        b['sales_revenue'] += _f(r.get('sales_revenue')) or 0.0
        b['stock'] += _f(r.get('stock')) or 0.0
        if r.get('is_active'):
            b['stock_active'] += _f(r.get('stock')) or 0.0
        b['safety_stock'] += _f(r.get('safety_stock')) or 0.0
        b['max_stock'] += _f(r.get('max_stock')) or 0.0

    out = []
    for b in sorted(groups.values(), key=lambda x: -x['sales_revenue']):
        units = sorted(b['units'])
        b['mixed'] = len(units) > 1
        b['unit'] = (primary_unit if (not b['mixed'] and primary_unit in units)
                     else (units[0] if units else primary_unit))
        b['units_list'] = units
        monthly = (b['sales_qty'] / (days / 30.4)) if (b['sales_qty'] and days) else None
        b['turnover'] = ((b['stock'] / monthly)
                         if (monthly and b['stock'] >= 1) else None)
        if b['turnover'] is not None and b['turnover'] > 60:
            b['turnover'] = None
        daily = (b['sales_qty'] / days) if (b['sales_qty'] and days) else None
        b['coverage_days'] = ((b['stock'] / daily) if (daily and b['stock']) else None)
        out.append(OrderedDict([(k, b[k]) for k in (
            'name', 'unit', 'mixed', 'units_list', 'sku_total', 'sku_active', 'in_matrix',
            'is_new', 'has_standards', 'sales_qty', 'sales_revenue', 'stock',
            'stock_active', 'safety_stock', 'max_stock', 'turnover', 'coverage_days')]))
    return out


def _turnover_histogram(rows):
    """Warehouse volume held in each turnover band, per product group.

    Turnover per the brief: stock at the end of the period divided by the average
    monthly sales of that period, read as months of cover. An article at 0.4 sits for
    roughly twelve days, which is what makes one-month steps the natural scale.

    The cell is the STOCK VOLUME of the articles in that band, in their own unit -
    not a count of articles. A count answers "how many positions"; the reader needs
    "how much space is tied up", and a hundred slow rolls weigh more than three
    hundred slow square metres.

    Bands run to twelve and then stay open: articles turning over more slowly than a
    year exist and still sell, so they get their own column rather than being folded
    into "no sales". Both that column and "no sales" are needed - never sold and sold
    slowly are different problems.

    A group trading in more than one unit is reported per unit: m2 and pieces cannot
    be added, and pretending otherwise produces a number that means nothing.
    """
    BANDS = [(i, i + 1) for i in range(12)]      # 0-1, 1-2, ... 11-12 months
    OPEN_END = 'более 12'
    NO_SALES = 'нет продаж'

    def _band(v):
        if v is None or v <= 0:
            return NO_SALES
        for lo, hi in BANDS:
            if lo < v <= hi:
                return f'{lo}\u2013{hi}'
        return OPEN_END

    # group -> unit -> band -> [volume, sku_count]
    grid = OrderedDict()
    for r in rows:
        g = r.get('group') or '(без группы)'
        u = r.get('uom') or '(без ед.)'
        cell = grid.setdefault(g, OrderedDict()).setdefault(u, OrderedDict())
        band = _band(r.get('turnover'))
        if band not in cell:
            cell[band] = [0.0, 0]
        cell[band][0] += _f(r.get('stock')) or 0.0
        cell[band][1] += 1

    out = []
    for g, units in grid.items():
        for u, cell in units.items():
            bands = OrderedDict()
            for lo, hi in BANDS:
                bands[f'{lo}\u2013{hi}'] = cell.get(f'{lo}\u2013{hi}', [0.0, 0])
            bands[OPEN_END] = cell.get(OPEN_END, [0.0, 0])
            bands[NO_SALES] = cell.get(NO_SALES, [0.0, 0])
            out.append(OrderedDict([
                ('name', g),
                ('unit', u),
                ('cells', bands),
                ('sku_total', sum(v[1] for v in cell.values())),
                ('volume_total', round(sum(v[0] for v in cell.values()), 2)),
                ('sku_open_end', bands[OPEN_END][1]),
                ('sku_no_sales', bands[NO_SALES][1]),
            ]))
    # groups first by volume, then by how much sits above twelve months
    out.sort(key=lambda r: (-r['volume_total'], -r['sku_open_end']))

    totals = OrderedDict()
    for r in out:
        for band, (vol, n) in r['cells'].items():
            b = totals.setdefault(band, [0.0, 0])
            b[0] += vol
            b[1] += n
    meta = OrderedDict([
        ('bands', [f'{lo}\u2013{hi}' for lo, hi in BANDS]),
        ('open_end', OPEN_END), ('no_sales', NO_SALES),
        ('totals', OrderedDict((k, [round(v[0], 2), v[1]]) for k, v in totals.items())),
        ('is_meta', True),
    ])
    out.append(meta)
    return out


def _sku_rows(task, division, groups, start, end, snap, product_q=None, days=None):
    """Every SKU of the selection with its standards, stock and sales.

    This is the "down to the article" level: one row per SKU, sortable by any
    column in the UI, so a group can be opened down to individual items.
    """
    from apps.assortment.models import AssortmentResultItem
    from apps.nomenclature.models import SKU
    from apps.sales.models import SalesHistory
    from apps.storage_standards.models import AssortmentStandard

    if not task or not _task_info(task)['standards_ready']:
        return []
    selected = set(AssortmentResultItem.objects.filter(task=task, selected=True)
                   .values_list('sku_id', flat=True))
    auto = set(AssortmentResultItem.objects.filter(task=task, auto_selected=True)
               .values_list('sku_id', flat=True))

    # The article list follows the task, not the standards table. A run examined
    # 4689 SKUs but produced standards for 3716 of them; the other 973 were left
    # out for lack of a sales history, 953 of them still hold stock, and none are
    # active - so listing only standards hid every inactive position with stock.
    examined = set(AssortmentResultItem.objects.filter(task=task)
                   .values_list('sku_id', flat=True))
    std = AssortmentStandard.objects.filter(task=task)
    if groups is not None:
        std = std.filter(sku__product_group__name__in=groups)
    if product_q is not None:
        std = std.filter(product_q)
    standards = {r['sku_id']: r for r in
                 std.values('sku_id', 'safety_stock', 'reorder_point', 'max_stock',
                            'forecast_model', 'abc_div', 'is_new', 'mape')}

    # Core significance lives on AssortmentResultItem, not AssortmentStandard
    sig_map = {r['sku_id']: r['core_significance']
               for r in AssortmentResultItem.objects.filter(task=task)
               .values('sku_id', 'core_significance')}

    # stock balance carried to the snapshot
    stock = {}
    sqs = _carried_sku_rows(division, groups, snap, product_q)
    for sku_id, q, uom in sqs:
        stock[sku_id] = (_f(q) or 0.0, uom)

    # Sales of the period per SKU, in natural units.
    # values().annotate() returns dicts, so unpack the values - iterating the rows
    # directly yielded the KEYS ('sku_id', 'q', 'r') and every SKU got zero.
    sales = {}
    sq = SalesHistory.objects.filter(date__gte=start, date__lte=end,
                                     warehouse__division=division)
    if groups is not None:
        sq = sq.filter(sku__product_group__name__in=groups)
    if product_q is not None:
        sq = sq.filter(product_q)
    for r in sq.values('sku_id').annotate(q=Sum('quantity'), r=Sum('revenue')):
        sales[r['sku_id']] = (_f(r['q']) or 0.0, _f(r['r']) or 0.0)

    rows = []
    # Iterate the SKUs the task examined, and take their standards where they exist.
    # A position without standards shows "нет данных" rather than being hidden.
    active = {s.pk: s.is_active for s in SKU.objects.filter(pk__in=examined)}
    for sku_id in examined:
        r = standards.get(sku_id)
        qty, uom = stock.get(sku_id, (0.0, None))
        sold, rev = sales.get(sku_id, (0.0, 0.0))
        ss = _f(r['safety_stock']) if r else None
        mx = _f(r['max_stock']) if r else None
        rop = _f(r['reorder_point']) if r else None
        # Turnover of a warehouse: stock divided by the sales it carried. Same
        # definition as the chart, where it is monthly sales over the month's
        # average stock - there the period is one month, here it is the chosen
        # window, and both divide sales by the stock that produced them.
        #
        # Guarded both ways: sales over stock was months-of-cover, not turnover,
        # and dividing by a near-empty balance explodes (2 units left against
        # 4239 sold gives 2119x, which says the article is gone).
        coverage = (qty / (sold / days)) if sold > 0 else None
        # Definition of record, the same one used by the chart and the overview tab:
        #     остаток на конец периода ÷ средние месячные продажи за период
        # which reads as months of cover. Dividing by the whole period's sales
        # (qty/sold) would give a twelfth of this for a twelve-month window, and the
        # figure would silently change with the length of the filter.
        monthly = (sold / (days / 30.4)) if (sold > 0 and days) else None
        turnover = (qty / monthly) if (monthly and qty >= 1) else None
        if turnover is not None and turnover > 60:
            turnover = None        # position is gone, not selling fast
        rows.append(OrderedDict([
            ('sku_id', sku_id),
            ('in_matrix', sku_id in selected),
            ('matrix_edit', (sku_id in selected) != (sku_id in auto)),
            ('is_active', bool(active.get(sku_id))),
            ('has_standards', r is not None),
            ('safety_stock', ss),
            ('reorder_point', rop),
            ('max_stock', mx),
            ('stock', qty),
            ('stock_ratio', (qty / ss) if (ss and ss > 0) else None),
            ('turnover', turnover),
            ('sales_qty', sold),
            ('sales_revenue', rev),
            ('model', r['forecast_model'] if r else None),
            ('abc', (r['abc_div'] or '—') if r else '—'),
            ('is_new', bool(r['is_new']) if r else False),
            ('core_significance', sig_map.get(sku_id)),
            ('mape', _f(r['mape']) if r else None),
            ('uom', uom),
        ]))
    # group membership comes from the SKU table, so apply the group/product cut
    # to the article list itself rather than only to the standards
    if groups is not None or product_q is not None:
        # The article list has to respect the same cut as everything else, and the
        # standards-based query above cannot do it: a SKU without standards is
        # exactly the one that would drop out. Filter on SKU directly - that is
        # why product_q is built with the sku__ prefix, stripped here.
        #
        # One query, not one per clause: rebuilding the filter inside the loop ran
        # 4694 queries and turned a 2-second response into 160 seconds.
        qs = SKU.objects.filter(pk__in=examined)
        if groups is not None:
            qs = qs.filter(product_group__name__in=groups)
        for clause in (product_q.children if product_q is not None else []):
            name = str(next(iter(clause)))
            value = list(clause)[1]
            if name.startswith('sku__'):
                name = name[len('sku__'):]
            qs = qs.filter(**{name: value})
        keep = set(qs.values_list('id', flat=True))
        rows = [r for r in rows if r['sku_id'] in keep]

    # names in one query
    ids = [r['sku_id'] for r in rows]
    info = {s.pk: (s.exchange_code, s.name, s.product_group_id, s.series, s.collection)
            for s in SKU.objects.filter(pk__in=ids)}
    from apps.nomenclature.models import ProductGroup
    pgs = {p.pk: p.name for p in ProductGroup.objects.all()}
    for r in rows:
        code_, name, pgid, series_, coll_ = info.get(r['sku_id'], (None, None, None, None, None))
        r['exchange_code'] = code_
        r['name'] = name
        r['group'] = pgs.get(pgid)
        r['series'] = series_
        r['collection'] = coll_
    rows.sort(key=lambda r: -(r['sales_revenue'] or 0))
    return rows


def _carried_sku_rows(division, groups, snap, product_q=None):
    """Carried stock rows for one division, as (sku_id, qty, unit)."""
    from apps.stock.models import StockLevel
    # No stock loaded -> no rows; the caller treats the SKU as holding 0.
    if snap is None:
        return []
    qs = StockLevel.objects.filter(date__lte=snap, division=division)
    if groups is not None:
        qs = qs.filter(sku__product_group__name__in=groups)
    if product_q is not None:
        qs = qs.filter(product_q)
    latest = {}
    for sku_id, uom, q in qs.order_by('sku_id', 'date').values_list(
            'sku_id', 'sku__unit_of_measure', 'stock_quantity'):
        latest[sku_id] = (q, uom)
    return [(sku, _f(q) or 0.0, u) for sku, (q, u) in latest.items()]



@login_required
@access.division_required
@access.division_required
def series_suggest(request):
    """Type-ahead over the «Серия» values.

    There are 1367 distinct series across 29015 articles, so the browser cannot be
    handed the list. The reader types a few letters and gets the matching names back,
    each with how many articles carry it - choosing from a list beats retyping a
    name exactly.

    Matching is case-insensitive and substring-based, so "сп" finds "Специи" without
    the reader having to remember the capitalisation.
    """
    from apps.nomenclature.models import SKU
    from django.db.models import Count

    q = (request.GET.get('q') or '').strip()
    limit = min(int(request.GET.get('limit') or 20), 100)
    qs = SKU.objects.exclude(series='').exclude(series__isnull=True)
    if q:
        qs = qs.filter(series__icontains=q)
    rows = (qs.values('series').annotate(n=Count('id'))
            .order_by('-n', 'series')[:limit])
    return JsonResponse({'query': q,
                         'results': [{'series': r['series'], 'sku_count': r['n']} for r in rows]})


def division_api(request):
    """Everything for one division: daily series, standards, clients, SKU list.

    Separate from dashboard_api on purpose. The overview tab compares divisions and
    must stay cheap; this one goes down to individual articles, so its queries are
    heavier and only run for the division actually being looked at.
    """
    from apps.nomenclature.models import SKU
    from apps.sales.models import SalesHistory

    first_date, last_date = _data_window()
    start, end, _ = _resolve_period(request)
    days = (end - start).days or 1
    snap = _snapshot_date(request, end)

    division = (request.GET.get('division') or '').strip()
    groups = _csv(request.GET.get('groups'))
    only_collections = _csv(request.GET.get('collections'))
    only_years = _csv(request.GET.get('years'))
    series_q = (request.GET.get('series') or '').strip()
    product_q = _product_q(only_collections, only_years, series_q)
    # Sales channels. The export carries two spellings of the distribution channel
    # ("Дистриб. и Розница" and "Дистр и розница."), which are the same business and
    # are merged for reporting; filtering by either keeps both.
    channels_q = _csv(request.GET.get('channels'))
    channel_q = Q()
    if channels_q:
        merged = [c for c in channels_q if merge_channel(c) == MERGED_LABEL]
        plain = [c for c in channels_q if c not in merged]
        channel_q = Q(channel__in=channels_q)
        if merged:
            channel_q |= Q(channel__iexact='дистриб. и розница')
            channel_q |= Q(channel__iexact='дистр и розница.')

    if not division:
        names = (SalesHistory.objects.exclude(warehouse__division='')
                 .values_list('warehouse__division', flat=True).distinct())
        division = next((v for v in names if v), '')

    task = _pick_task(division, start.isoformat(), end.isoformat())
    info = _task_info(task)

    series, units = _division_series(start, end, division, groups, snap, product_q, channel_q)
    months = sorted({row['date'][:7] for row in series})

    # Coverage needs one denominator, so pick the unit that carries the most sales
    # for this selection. A division that trades m2 and pieces has two different
    # coverages, and showing one without saying which unit it refers to would
    # mislead. The primary unit is named in the UI next to the figure.
    by_unit = (SalesHistory.objects.filter(date__gte=start, date__lte=end,
                                           warehouse__division=division)
               .filter(product_q if product_q is not None else Q(pk__gte=1))
               .filter(channel_q if channel_q is not None else Q(pk__gte=1)))
    if groups is not None:
        by_unit = by_unit.filter(sku__product_group__name__in=groups)
    unit_sales = {}
    for u, q in by_unit.values('sku__unit_of_measure').annotate(q=Sum('quantity')).values_list(
            'sku__unit_of_measure', 'q'):
        if u:
            unit_sales[u] = (_f(q) or 0.0)
    primary_unit = max(unit_sales, key=unit_sales.get) if unit_sales else (units[0] if units else None)
    group_focus = (request.GET.get('group_focus') or '').strip()
    # Clicking a group row focuses that group. It has to reach the standards too -
    # computed separately, they were left showing the whole division while the table
    # below showed one group, and the reader saw the same numbers in two places that
    # were supposed to agree.
    std_groups = list(groups) if groups is not None else None
    if group_focus:
        std_groups = [group_focus]
    monthly_std = _monthly_standards(division, months, std_groups, product_q)
    # name the unit the monthly coverage is measured in
    for row in monthly_std:
        row['unit'] = primary_unit

    # turnover and coverage per month: that month's sales against the balance
    # that was in force on its last day
    # Monthly figures in the primary unit, so stock and sales refer to the same thing.
    primary_sales = {}
    sq = (SalesHistory.objects.filter(date__gte=start, date__lte=end,
                                      warehouse__division=division)
          .filter(product_q if product_q is not None else Q(pk__gte=1))
          .filter(channel_q if channel_q is not None else Q(pk__gte=1)))
    if groups is not None:
        sq = sq.filter(sku__product_group__name__in=groups)
    if primary_unit:
        sq = sq.filter(sku__unit_of_measure=primary_unit)
    for r in sq.values('date').annotate(q=Sum('quantity')):
        m = r['date'].strftime('%Y-%m')
        primary_sales[m] = primary_sales.get(m, 0.0) + (_f(r['q']) or 0.0)

    for row in monthly_std:
        ms = [x for x in series if x['date'][:7] == row['month']]
        row['sales_qty'] = primary_sales.get(row['month'], 0.0)
        row['stock_by_unit'] = ms[-1]['stock_by_unit'] if ms else {}
        # Turnover of a warehouse: average stock of the month divided by the sales
        # of that month. Using the closing balance instead would divide one day's
        # figure by a month's selling, and the average is what actually sat on the
        # shelves while the month was traded.
        avg_stock = (sum((x['stock_by_unit'] or {}).get(row['unit'], 0.0) for x in ms) / len(ms)) if ms else None
        row['avg_stock'] = avg_stock
        daily = (row['sales_qty'] / row['days']) if row['sales_qty'] else None
        row['coverage_days'] = ((avg_stock / daily)
                                if (daily and avg_stock is not None) else None)
        # Definition from the brief: средние остатки месяца ÷ продажи месяца.
        #
        # Note what this is and is not. days/coverage is algebraically the same
        # number (avg_stock / (sales/days) / days -> avg_stock/sales), so the
        # earlier "turnover" already WAS this ratio - relabelling it changed no
        # mathematics. What was genuinely wrong is the table below, which divided
        # a closing balance by twelve months of sales and so produced figures
        # twelve times too small and dependent on the length of the filter.
        row['turnover'] = ((avg_stock / row['sales_qty'])
                           if (row['sales_qty'] and avg_stock) else None)

    # The UI shows 400 articles at a time and filters client-side, so the whole
    # list is built but only a slice travels. 3.2 MB per click was most of the
    # 24-second page load; the counts used by the summary come from the full set.
    skus_all = _sku_rows(task, division, groups, start, end, snap, product_q, days)
    summary_skus = skus_all

    # The article filters run here, not in the browser. Filtering a capped page
    # client-side would quietly hide rows, so the choice is applied to the full set
    # and only the result is cut down for display.
    which = (request.GET.get('sku_filter') or 'all').strip()
    # Active assortment is a separate axis from the rule filters above: it narrows
    # the same full set by a nomenclature attribute, and combines with whichever
    # rule is chosen rather than replacing it.
    # Snapshot before the article-level selectors narrow the set: the group table
    # sits above those selectors and must keep adding up to the headline figures.
    rows_by_group_src = list(skus_all)

    # Clicking a group row narrows the article list to that group. Applied here, on
    # the full set, for the same reason as every other filter: the response carries
    # one page, so narrowing it in the browser would filter the page and present it
    # as the group.
    if group_focus:
        skus_all = [r for r in skus_all if (r.get('group') or '(без группы)') == group_focus]

    active_sel = (request.GET.get('sku_active') or '').strip()
    if active_sel == '1':
        skus_all = [r for r in skus_all if r['is_active']]
    elif active_sel == '0':
        skus_all = [r for r in skus_all if not r['is_active']]

    # Turnover threshold: a comparison plus a number, applied to the full set like
    # every other selector. Both halves are required - a comparison with no value
    # would otherwise silently mean "below zero" and empty the list.
    # Stock volume threshold, same shape as the turnover one. The figure is the
    # closing balance in the article's own unit, so it is compared against the same
    # "stock" the table shows.
    stock_cmp = (request.GET.get('stock_cmp') or '').strip()
    stock_val = (request.GET.get('stock_val') or '').strip()
    if stock_cmp in ('<', '>') and stock_val:
        try:
            sv = float(stock_val)
        except ValueError:
            sv = None
        if sv is not None:
            if stock_cmp == '<':
                skus_all = [r for r in skus_all
                            if (r.get('stock') or 0) < sv]
            else:
                skus_all = [r for r in skus_all
                            if (r.get('stock') or 0) > sv]

    turn_cmp = (request.GET.get('turn_cmp') or '').strip()
    turn_val = (request.GET.get('turn_val') or '').strip()
    if turn_cmp in ('<', '>') and turn_val:
        try:
            tv = float(turn_val)
        except ValueError:
            tv = None
        if tv is not None:
            if turn_cmp == '<':
                skus_all = [r for r in skus_all
                            if r.get('turnover') is not None and r['turnover'] < tv]
            else:
                skus_all = [r for r in skus_all
                            if r.get('turnover') is not None and r['turnover'] > tv]

    if which == 'matrix':
        picked = [r for r in skus_all if r['in_matrix']]
    elif which == 'edited':
        picked = [r for r in skus_all if r['matrix_edit']]
    elif which == 'new':
        picked = [r for r in skus_all if r['is_new']]
    elif which == 'over':
        picked = [r for r in skus_all if r['stock_ratio'] is not None and r['stock_ratio'] > OVERSTOCK_X]
    elif which == 'under':
        picked = [r for r in skus_all if r['stock_ratio'] is not None and r['stock_ratio'] < 0.2]
    elif which == 'no_std':
        picked = [r for r in skus_all if not r['has_standards']]
    elif which == 'inactive_stock':
        picked = [r for r in skus_all if not r['is_active'] and (r['stock'] or 0) > 0]
    elif which == 'active_stock':
        picked = [r for r in skus_all if r['is_active'] and (r['stock'] or 0) > 0]
    else:
        picked = skus_all
    # Sorting happens here too: with one page of results per response, sorting in
    # the browser would order only that page and call it the whole list.
    sort_key = (request.GET.get('sort') or 'sales_revenue').strip()
    descending = (request.GET.get('dir') or 'desc').strip() == 'desc'

    def _sort_value(r):
        v = r.get(sort_key)
        if sort_key in ('exchange_code', 'name', 'group', 'abc', 'series', 'collection'):
            return (str(v) if v is not None else '')
        if v is None:
            return None
        return v

    # sort() takes a key, not a comparator, so pair each row with a comparable
    # tuple: (missing_data_flag, value). Rows without data sort last in both
    # directions, which is what a reader expects.
    def _key(r):
        v = _sort_value(r)
        if v is None:
            return (1, 0.0 if not descending else 0.0, '')
        if isinstance(v, str):
            return (0, 0.0, v)
        return (0, v, '')

    picked.sort(key=_key, reverse=descending)
    skus = picked[:SKU_PAGE_SIZE]

    sales = (SalesHistory.objects.filter(date__gte=start, date__lte=end,
                                         warehouse__division=division)
             .filter(product_q if product_q is not None else Q(pk__gte=1))
             .filter(channel_q if channel_q is not None else Q(pk__gte=1)))
    if groups is not None:
        sales = sales.filter(sku__product_group__name__in=groups)
    clients = _clients_by_channel(sales, 0.05)

    total_qty = sum(primary_sales.values()) if primary_unit else sum(x['sales_qty'] for x in series)
    total_rev = sum(x['sales_revenue'] for x in series)
    end_by_unit = series[-1]['stock_by_unit'] if series else {}
    daily = (total_qty / days) if total_qty else None

    return JsonResponse({
        'window': {'start': start.isoformat(), 'end': end.isoformat(),
                   'days': days, 'months': round(days / 30.4)},
        'stock_date': snap.isoformat() if snap else None,
        'data_range': {'first': first_date.isoformat(), 'last': last_date.isoformat()},
        'period_choices': _period_choices(first_date, last_date),
        'division': division,
        'divisions_all': sorted({v for v in SalesHistory.objects
                                 .exclude(warehouse__division='')
                                 .values_list('warehouse__division', flat=True).distinct() if v}),
        'groups_all': sorted({v for v in SKU.objects.exclude(product_group__isnull=True)
                              .values_list('product_group__name', flat=True).distinct() if v}),
        'groups': groups,
        'collections_all': sorted({v for v in SKU.objects.exclude(collection='')
                                   .values_list('collection', flat=True).distinct() if v}),
        'years_all': sorted({v for v in SKU.objects.exclude(collection_year__isnull=True)
                             .values_list('collection_year', flat=True).distinct()},
                            reverse=True),
        'series_query': series_q,
        'channels_all': sorted({v for v in SalesHistory.objects
                                .exclude(channel='')
                                .values_list('channel', flat=True).distinct() if v}),
        'channels': channels_q,
        # Stock is a balance and has no channel, so filtering sales by channel
        # while stock stays whole makes coverage meaningless. The UI says so.
        'channel_filter_affects_coverage': bool(channels_q),
        'task': info,
        'series': series,
        'units': units,
        'primary_unit': primary_unit,
        'sales_by_unit': unit_sales,
        'monthly_standards': monthly_std,
        'clients': clients,
        'skus': skus,
        'sku_total': len(skus_all),
        'sku_shown': len(skus),
        'groups_table': _group_table(rows_by_group_src, primary_unit, days or 1, end),
        'turnover_histogram': _turnover_histogram(rows_by_group_src),
        'sku_filter_applied': which,
        'sku_filtered_total': len(picked),
        'summary': {
            'sales_qty': total_qty,
            'sales_revenue': total_rev,
            'stock_by_unit': end_by_unit,
            'daily_qty': daily,
            'coverage_days': (end_by_unit.get(primary_unit) / daily)
                             if daily and primary_unit else None,
            # end_by_unit is summed over the calculation task's positions, the same
            # set the group table and the band table are built from. Say so, because
            # the division total over ALL positions holding stock is a different and
            # larger number, and showing one under the heading "total" while the table
            # below shows the other reads as a bug.
            'stock_scope': 'позиции расчётного задания',
            'in_matrix': sum(1 for r in summary_skus if r['in_matrix']),
            'matrix_edits': sum(1 for r in summary_skus if r['matrix_edit']),
            'is_new': sum(1 for r in summary_skus if r['is_new']),
            'is_active': sum(1 for r in summary_skus if r['is_active']),
            'no_standards': sum(1 for r in summary_skus if not r['has_standards']),
        },
    })


@login_required
@access.division_required
def dashboard_alert_sku(request):
    """SKU rows behind one "needs attention" rule (for the drill-down list)."""
    from apps.assortment.models import AssortmentResultItem
    from apps.nomenclature.models import SKU
    from apps.sales.models import SalesHistory
    from apps.storage_standards.models import AssortmentStandard

    code = (request.GET.get('code') or '').strip()
    div = (request.GET.get('division') or '').strip()
    limit = min(500, int(request.GET.get('limit') or 200))

    start, end, _ = _resolve_period(request)
    snap = _snapshot_date(request, end)
    task = _pick_task(div, start.isoformat(), end.isoformat())
    if not task or not _task_info(task)['standards_ready']:
        return JsonResponse({'rows': [], 'total': 0, 'note': 'нет рассчитанных нормативов'})

    stock_map = {}
    if snap:
        from apps.stock.models import StockLevel
        stock_map = {sid: (_f(q) or 0.0) for sid, q in
                     StockLevel.objects.filter(date=snap).values_list('sku_id', 'stock_quantity')}

    std = AssortmentStandard.objects.filter(task=task)
    rows, total = [], 0

    if code in ('overstock', 'understock', 'zero_ss'):
        for sku_id, ss, model, abc in std.values_list('sku_id', 'safety_stock', 'forecast_model', 'abc_div'):
            ss = _f(ss) or 0.0
            st = stock_map.get(sku_id, 0.0)
            hit = (ss > 0 and st > OVERSTOCK_X * ss) if code == 'overstock' else \
                  (ss > 0 and st < UNDERSTOCK_X * ss) if code == 'understock' else \
                  (ss == 0 and model not in ('нет данных', '-', None))
            if hit:
                total += 1
                if len(rows) < limit:
                    rows.append({'sku_id': sku_id, 'safety_stock': ss, 'stock': st,
                                 'ratio': (st / ss) if ss else None, 'abc': abc,
                                 'model': model})
    elif code == 'dead_stock':
        sold = set(SalesHistory.objects
                   .filter(date__gte=start, date__lte=end)
                   .filter(warehouse__division=div).values_list('sku_id', flat=True))
        for sku_id in stock_map:
            if stock_map[sku_id] > 0 and sku_id not in sold:
                total += 1
                if len(rows) < limit:
                    rows.append({'sku_id': sku_id, 'stock': stock_map[sku_id]})
    elif code == 'no_stock':
        sel = AssortmentResultItem.objects.filter(task=task, selected=True)
        for sku_id in sel.values_list('sku_id', flat=True):
            if stock_map.get(sku_id, 0.0) <= 0:
                total += 1
                if len(rows) < limit:
                    rows.append({'sku_id': sku_id, 'stock': 0.0})

    # attach names in one query
    ids = [r['sku_id'] for r in rows]
    info = {s.pk: (s.exchange_code, s.name, s.product_group_id, s.unit_of_measure)
            for s in SKU.objects.filter(pk__in=ids)}
    from apps.nomenclature.models import ProductGroup
    pgs = {p.pk: p.name for p in ProductGroup.objects.all()}
    for r in rows:
        code_, name, pgid, uom = info.get(r['sku_id'], (None, None, None, None))
        r['exchange_code'] = code_
        r['name'] = name
        r['group'] = pgs.get(pgid)
        r['uom'] = uom

    rows.sort(key=lambda r: -(r.get('ratio') or 0))
    return JsonResponse({'rows': rows, 'total': total, 'code': code, 'division': div})


@login_required
@access.division_required
def kpi_api(request):
    """Legacy KPI endpoint kept for older widgets."""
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
        'total_revenue': float(SalesHistory.objects.aggregate(t=Sum('revenue'))['t'] or 0),
        'assortment_count': AssortmentResultItem.objects.filter(selected=True).count(),
        'monthly_sales': monthly,
    })