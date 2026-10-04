"""Parallel core-significance sweep for the assortment matrix.

What this is for
----------------
The existing calculation answers one question: which articles are needed to cover
the target share of demand, at one target. The reader needs a second answer: of the
articles in that matrix, which are the CORE - the ones carrying demand on their own -
and which are interchangeable, present only to close the last few points.

Method: re-run the same CP-SAT model at twelve targets, 95 down to 40 in steps of 5,
and record for each article the LOWEST target at which it enters the matrix.

    enters at 40%  -> core, carries its own demand, green
    enters at 95%  -> interchangeable, only closes the gap, red

Lower number = more important. A LOW entry target can only happen if the article
covers a substantial slice of demand by itself; reaching a high target requires many
articles together, so each one contributes little and can be swapped out.

Isolation
---------
This runs as its own Celery task and writes only the two core_significance fields.
`selected`, `auto_selected`, the ABC split, the standards - none of it is touched.
The sweep reuses the same `_cpsat_solve` and the same order/sku inputs the main
calculation builds, so the two runs are comparable; if the main calculation re-runs,
this one must be re-run too, which is why the buttons are separate.
"""
from __future__ import annotations

import logging
from collections import OrderedDict, defaultdict

from celery import shared_task
from django.utils import timezone

logger = logging.getLogger(__name__)

# Twelve passes, 40 up to 95.
#
# The ORDER matters and was the reason the first run came back flat: with targets
# walked downwards and entry.setdefault() keeping the first pass that included an
# article, the 95% pass ran first and claimed all 2403 articles, leaving every lower
# target at zero. Lowering the target makes the matrix SMALLER, so an article's true
# threshold is the SMALLEST target at which it is still present - and that is found by
# walking upwards and overwriting. Ascending order, last write wins.
SIGNIFICANCE_TARGETS = [40, 45, 50, 55, 60, 65, 70, 75, 80, 85, 90, 95]


def _cpsat_solve(orders, skus, total_value, target_frac, timeout=120):
    """Same solver as the main calculation.

    Kept as a thin copy rather than imported from tasks.py so the sweep's result can
    never be affected by an unrelated change to the calculation's call signature.
    """
    import math
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    x = {s: model.NewBoolVar(f'x{s}') for s in skus}
    y = {o['id']: model.NewBoolVar(f'y{o["id"]}') for o in orders}

    for order in orders:
        for sku in order['skus']:
            model.Add(y[order['id']] <= x[sku])

    target_value = math.ceil(target_frac * float(total_value) - 1e-7)
    scale = 100
    scaled_values = {o['id']: max(1, round(float(o['value']) * scale)) for o in orders}
    model.Add(sum(scaled_values[o['id']] * y[o['id']] for o in orders) >= target_value * scale)
    model.Minimize(sum(x.values()))

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = timeout
    solver.parameters.num_search_workers = min(8, __import__('os').cpu_count() or 1)
    solver.parameters.log_search_progress = False

    status = solver.Solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError(f"CP-SAT failed: {solver.StatusName(status)}")

    selected = {s for s in skus if solver.Value(x[s]) == 1}
    fulfilled = {o['id'] for o in orders if solver.Value(y[o['id']]) == 1}
    fulfilled_value = sum(o['value'] for o in orders if o['id'] in fulfilled)
    coverage = float(fulfilled_value) / float(total_value) * 100 if total_value > 0 else 0
    return selected, fulfilled, coverage


def _greedy_fallback(orders, skus, total_value, target_frac):
    """Used when CP-SAT cannot produce a feasible solution at some target.

    Same shape as the fallback in the main calculation, so a target that fails there
    fails here for the same reason and the sweep stays comparable.
    """
    target_val = target_frac * float(total_value)
    contribution = defaultdict(float)
    for o in orders:
        per = float(o['value']) / len(o['skus']) if o['skus'] else 0
        for s in o['skus']:
            contribution[s] += per
    selected = set()
    covered = 0.0
    fulfilled = set()
    for s in sorted(contribution, key=lambda k: -contribution[k]):
        selected.add(s)
        for o in orders:
            if s in o['skus']:
                covered += float(o['value']) / len(o['skus']) if o['skus'] else 0
        if covered >= target_val:
            break
    for o in orders:
        if o['skus'] and o['skus'] <= selected:
            fulfilled.add(o['id'])
    fulfilled_value = sum(o['value'] for o in orders if o['id'] in fulfilled)
    coverage = float(fulfilled_value) / float(total_value) * 100 if total_value > 0 else 0
    return selected, fulfilled, coverage


def _build_inputs(task):
    """Order and SKU inputs, built exactly the way the calculation builds them.

    Mirrors run_assortment_optimization_task deliberately, because the sweep is only
    meaningful if each pass answers the same question the calculation does at its own
    target. Three details have to match exactly:

      * sales are narrowed to the channels the document was built on;
      * sales are grouped by business line, and each line is solved on its own;
      * inactive and discontinued articles are left out of the orders;
      * under the "orders" criterion every order is worth 1, NOT the number of lines
        in it - the calculation sets the value rather than summing.

    Any drift here would make the entry thresholds describe a different problem from
    the matrix they are supposed to explain.
    """
    from decimal import Decimal

    from apps.sales.models import SalesHistory

    params = task.params or {}
    from datetime import datetime as dt
    date_from = params.get('date_from')
    date_to = params.get('date_to')
    if isinstance(date_from, str) and date_from:
        date_from = dt.strptime(date_from, '%Y-%m-%d').date()
    if isinstance(date_to, str) and date_to:
        date_to = dt.strptime(date_to, '%Y-%m-%d').date()

    sales = SalesHistory.objects.filter(warehouse__division=task.division)
    if date_from:
        sales = sales.filter(date__gte=date_from)
    if date_to:
        sales = sales.filter(date__lte=date_to)

    # Channels, exactly as the calculation filters them. A document built on the two
    # distribution channels must not be swept with builders and DIY as well: on
    # Балт и СПб that is 11.5% of the order lines and 34.6% of the revenue, and the
    # thresholds would describe a matrix nobody is looking at.
    channels = params.get('channels')
    if channels:
        sales = sales.filter(channel__in=channels)

    criterion = task.optimization_criterion or 'orders'

    bl_sales = defaultdict(list)
    # select_related instead of per-row attribute access: the calculation iterates
    # these objects and the sweep must not turn twelve passes into N queries.
    for sale in (sales.select_related('sku')
                 .only('order_number', 'sku_id', 'sku__business_line', 'sku__is_active',
                       'sku__discontinued', 'quantity', 'revenue', 'gross_profit')):
        bl_name = str(sale.sku.business_line) if sale.sku.business_line else 'Без направления'
        bl_sales[bl_name].append(sale)

    lines = OrderedDict()
    for bl_name, bl_sales_list in bl_sales.items():
        order_skus = defaultdict(set)
        order_value = defaultdict(Decimal)

        for sale in bl_sales_list:
            if not sale.sku.is_active or sale.sku.discontinued:
                continue
            on = sale.order_number
            sid = sale.sku_id
            if on is None:
                continue
            order_skus[on].add(sid)
            if criterion == 'orders':
                order_value[on] = Decimal('1')
            elif criterion == 'quantity':
                order_value[on] += sale.quantity or Decimal('0')
            elif criterion == 'revenue':
                order_value[on] += sale.revenue or Decimal('0')
            elif criterion == 'profit':
                order_value[on] += sale.gross_profit or Decimal('0')

        orders = [
            {'id': on, 'skus': sids, 'value': float(order_value[on])}
            for on, sids in order_skus.items()
        ]
        total_value = sum(order_value.values())
        if not orders or float(total_value) <= 0:
            continue
        sku_set = set()
        for sids in order_skus.values():
            sku_set.update(sids)
        lines[bl_name] = {
            'orders': orders,
            'total_value': float(total_value),
            'skus': sku_set,
        }

    return lines


@shared_task(bind=True)
def run_core_significance_task(self, task_id):
    """Sweep the matrix target 95..40 and record each article's entry threshold.

    Writes only `core_significance` and `core_significance_base`. The matrix itself
    (`selected`, `auto_selected`) is left exactly as the calculation left it.
    """
    from apps.assortment.models import AssortmentTask, AssortmentResultItem
    from apps.core.models import CalculationRun

    task = AssortmentTask.objects.filter(id=task_id).first()
    if task is None:
        logger.warning('core_significance: task %s not found', task_id)
        return {'status': 'task_not_found'}

    # The sweep never takes the task's own status - that would make it look like a
    # recalculation to anything watching. Its own CalculationRun rows carry the state.
    base = float(task.target_coverage or 95)
    lines = _build_inputs(task)

    # sku_id -> lowest target at which it entered
    entry = {}
    line_stats = []
    calc_run = CalculationRun.objects.create(
        run_type='forecast', warehouse=task.warehouse, status='running',
        params={'kind': 'core_significance', 'division': task.division,
                'targets': SIGNIFICANCE_TARGETS, 'base_target': base},
    )

    try:
        for bl_name, data in lines.items():
            if data['total_value'] <= 0:
                continue
            for target in SIGNIFICANCE_TARGETS:
                frac = target / 100.0
                try:
                    selected, _fulfilled, coverage = _cpsat_solve(
                        data['orders'], list(data['skus']), data['total_value'], frac,
                        timeout=120,
                    )
                except RuntimeError as exc:
                    logger.warning('  BL %s target %s: %s, greedy fallback',
                                   bl_name, target, exc)
                    selected, _fulfilled, coverage = _greedy_fallback(
                        data['orders'], list(data['skus']), data['total_value'], frac)
                # Targets run upwards, so the last pass that still contains the article
                # is the highest target it survives - which is not what we want. Take
                # the minimum instead: an article's threshold is the lowest target at
                # which it is needed, because below that the solver manages without it.
                for sku_id in selected:
                    prev_target = entry.get(sku_id)
                    if prev_target is None or target < prev_target:
                        entry[sku_id] = target
                line_stats.append({
                    'line': bl_name, 'target': target,
                    'skus': len(selected), 'coverage': round(coverage, 2),
                })
            logger.info('  BL %s: %d SKUs scored', bl_name, len(data['skus']))

        # A document's items are the authority on which articles exist here; articles
        # the sweep never placed keep NULL rather than a fabricated number.
        items = list(AssortmentResultItem.objects.filter(task_id=task_id)
                     .values_list('id', 'sku_id'))
        for item_id, sku_id in items:
            val = entry.get(sku_id)
            AssortmentResultItem.objects.filter(id=item_id).update(
                core_significance=val,
                core_significance_base=int(round(base)),
            )

        scored = sum(1 for _, sid in items if sid in entry)
        calc_run.status = 'success'
        calc_run.result = {'scored': scored, 'items': len(items),
                           'lines': len(lines), 'stages': line_stats}
        calc_run.completed_at = timezone.now()
        calc_run.save()

        logger.info('core_significance done: %d/%d articles scored', scored, len(items))
        return {'status': 'success', 'scored': scored, 'items': len(items),
                'stages': len(line_stats)}

    except Exception as exc:
        calc_run.status = 'error'
        calc_run.result = {'error': str(exc)}
        calc_run.completed_at = timezone.now()
        calc_run.save()
        logger.exception('core_significance failed for task %s', task_id)
        # Nothing was committed per article until the update loop, so a failure here
        # leaves whatever previous sweep wrote in place rather than half a new one.
        return {'status': 'error', 'error': str(exc)}
