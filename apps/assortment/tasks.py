from celery import shared_task
from django.utils import timezone
from decimal import Decimal
from collections import defaultdict
from django.db.models import Count, Sum
from django.db import transaction
import logging

logger = logging.getLogger(__name__)


def abc_class(share, threshold_a=80, threshold_b=95):
    """A = top threshold_a% revenue, B = threshold_a-threshold_b%, C = >threshold_b%"""
    if share <= threshold_a:
        return 'A'
    elif share <= threshold_b:
        return 'B'
    return 'C'


def _cpsat_solve(orders, skus, total_value, target_frac, timeout=120):
    """
    CP-SAT solver: minimize SKU count while covering >= target_frac of total_value.

    Args:
        orders: list of dicts [{'id': order_num, 'skus': set(sku_ids), 'value': float}]
        skus: list of all sku_ids in this business line
        total_value: sum of order values
        target_frac: target coverage fraction (0.0-1.0)
        timeout: solver timeout in seconds

    Returns:
        (selected_skus_set, fulfilled_orders_set, actual_coverage)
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
    # Scale values to avoid float precision issues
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
        raise RuntimeError(f"CP-SAT failed: status={solver.StatusName(status)}, no feasible solution")

    selected = {s for s in skus if solver.Value(x[s]) == 1}
    fulfilled = {o['id'] for o in orders if solver.Value(y[o['id']]) == 1}

    fulfilled_value = sum(o['value'] for o in orders if o['id'] in fulfilled)
    coverage = float(fulfilled_value) / float(total_value) * 100 if total_value > 0 else 0

    return selected, fulfilled, coverage


@shared_task(bind=True)
def run_assortment_optimization_task(self, task_id):
    """
    Run assortment matrix optimization by division.
    Computes: greedy optimization, ABC classification, order/customer counts, new product flags.
    """
    from .models import AssortmentTask
    from apps.storage_standards.models import AssortmentStandard
    from apps.assortment.models import AssortmentResultItem
    from apps.sales.models import SalesHistory
    from apps.stock.models import StockLevel
    from apps.nomenclature.models import SKU
    from apps.core.models import CalculationRun, SystemSetting

    task = AssortmentTask.objects.get(id=task_id)

    # Load settings
    def get_setting(key, default):
        try:
            return SystemSetting.objects.get(key=key, scope='global').value
        except SystemSetting.DoesNotExist:
            return default

    abc_a = int(get_setting('abc_threshold_a', 80))
    abc_b = int(get_setting('abc_threshold_b', 95))
    new_months = int(get_setting('new_product_months', 12))

    try:
        task.status = 'running'
        task.started_at = timezone.now()
        task.save()

        calc_run = CalculationRun.objects.create(
            run_type='assortment', warehouse=task.warehouse,
            status='running',
            params={'target_coverage': float(task.target_coverage),
                    'optimization_criterion': task.optimization_criterion,
                    'division': task.division},
        )

        # --- Gather sales for this division (filtered by date range) ---
        params = task.params or {}
        date_from = params.get('date_from')
        date_to = params.get('date_to')

        # Parse string dates to date objects
        from datetime import datetime as dt
        if isinstance(date_from, str) and date_from:
            date_from = dt.strptime(date_from, '%Y-%m-%d').date()
        else:
            date_from = None
        if isinstance(date_to, str) and date_to:
            date_to = dt.strptime(date_to, '%Y-%m-%d').date()
        else:
            date_to = None

        _use_head = bool((task.params or {}).get('use_head_division', True))
        if _use_head:
            sales = SalesHistory.objects.filter(
                warehouse__head_division=task.division,
            ).select_related('sku', 'sku__business_line')
        else:
            sales = SalesHistory.objects.filter(
                warehouse__division=task.division,
            ).select_related('sku', 'sku__business_line')

        if date_from:
            sales = sales.filter(date__gte=date_from)
        if date_to:
            sales = sales.filter(date__lte=date_to)

        # Filter by selected channels
        channels = params.get('channels')
        if channels:
            sales = sales.filter(channel__in=channels)

        # --- Group sales by business line ---
        bl_sales = defaultdict(list)
        for sale in sales:
            bl_name = str(sale.sku.business_line) if sale.sku.business_line else 'Без направления'
            bl_sales[bl_name].append(sale)

        logger.info(f"Task {task_id}: division={task.division}, business_lines={list(bl_sales.keys())}")

        # --- Calculate new products BEFORE the optimization loop ---
        # Needed to exclude new products from orders when include_new=False.
        # Uses the same logic as the result-saving section below.
        from dateutil.relativedelta import relativedelta
        from django.db.models import Max, Min

        include_new = params.get('include_new', True)
        if date_to:
            cutoff_date = date_to - relativedelta(months=new_months)
        else:
            last_sale_date = sales.aggregate(last=Max('date'))['last']
            if last_sale_date:
                cutoff_date = last_sale_date - relativedelta(months=new_months)
            else:
                cutoff_date = timezone.now().date() - relativedelta(months=new_months)

        if _use_head:
            # stock is stored by physical division string; for head mode we need
            # stock of all warehouses whose head_division == task.division.
            from apps.warehouses.models import Warehouse as _Wh
            _head_divs = list(_Wh.objects.filter(head_division=task.division).values_list('division', flat=True).distinct())
            if not _head_divs:
                _head_divs = [task.division]
            first_dates = StockLevel.objects.filter(
                division__in=_head_divs,
                stock_quantity__gt=0
            ).values('sku_id').annotate(
                first_date=Min('date')
            )
        else:
            first_dates = StockLevel.objects.filter(
                division=task.division,
                stock_quantity__gt=0
            ).values('sku_id').annotate(
                first_date=Min('date')
            )
        first_stock_dates = {fd['sku_id']: fd['first_date'] for fd in first_dates if fd['first_date']}
        if _use_head:
            history_start = StockLevel.objects.filter(
                division__in=_head_divs
            ).aggregate(start=Min('date'))['start']
        else:
            history_start = StockLevel.objects.filter(
                division=task.division
            ).aggregate(start=Min('date'))['start']
        new_products = set()
        for fd in first_dates:
            if fd['first_date'] and fd['first_date'] > cutoff_date:
                new_products.add(fd['sku_id'])

        logger.info(f"Task {task_id}: {len(new_products)} new products, include_new={include_new}")

        # --- Статистическая очистка выборки (min_sales_count + IQR) ---
        # Объединяет строки отгрузки в реализации (заказ × артикул), отсекает
        # артикулы с числом реализаций меньше порога, затем убирает верхние
        # IQR-выбросы по объёму. Исходные строки SalesHistory не меняются —
        # очищенная выборка строится заново на каждом запуске.
        from .cleaning import (
            clean_for_optimization, DEFAULT_MIN_SALES_COUNT, DEFAULT_IQR_K,
            REASON_INACTIVE, REASON_MIN, REASON_IQR, REASON_NEW, REASON_NOT_SELECTED,
        )
        min_sales_count = params.get('min_sales_count', DEFAULT_MIN_SALES_COUNT)
        iqr_k = params.get('iqr_k', DEFAULT_IQR_K)
        cleaned_bl, cleaning_out = clean_for_optimization(
            sales, min_sales_count, iqr_k,
            include_new=include_new, new_products=new_products,
        )
        cleaning_reasons = cleaning_out['reasons']
        cleaning_stats = cleaning_out['stats']

        # --- Два прогона CP-SAT для определения причины исключения SKU ---
        # A: промежуточная выборка (после min_sales, С выбросами) — без сглаживания.
        # B: финальная выборка (после IQR) — с сглаживанием.
        # SKU, вошедший в A, но не вошедший в B, исключён именно сглаживанием.
        def _build_orders(impls):
            """Построить заказы из списка реализаций для одного прогона CP-SAT."""
            order_skus = defaultdict(set)
            order_value = defaultdict(Decimal)
            order_clients = defaultdict(set)
            sku_total = defaultdict(Decimal)
            for impl in impls:
                on = impl['order']
                sid = impl['sku']
                if not impl['is_active'] or impl['discontinued']:
                    continue
                if not include_new and sid in new_products:
                    continue
                order_skus[on].add(sid)
                order_clients[on].update(impl['clients'])
                if task.optimization_criterion == 'orders':
                    order_value[on] = Decimal('1')
                elif task.optimization_criterion == 'quantity':
                    order_value[on] += Decimal(str(impl['qty']))
                elif task.optimization_criterion == 'revenue':
                    order_value[on] += Decimal(str(impl['revenue']))
                elif task.optimization_criterion == 'profit':
                    order_value[on] += Decimal(str(impl['profit']))
                sku_total[sid] += Decimal(str(impl['revenue']))
            empty_orders = [on for on, sids in order_skus.items() if not sids]
            for on in empty_orders:
                del order_skus[on]
                del order_value[on]
                order_clients.pop(on, None)
            return order_skus, order_value, order_clients, sku_total

        def _solve(orders_data, sku_list, total_value, target_frac):
            """CP-SAT на готовом наборе заказов. Возвращает (selected, fulfilled, coverage)."""
            try:
                selected, fulfilled_orders, coverage = _cpsat_solve(
                    orders_data, sku_list, float(total_value), target_frac, timeout=120
                )
            except RuntimeError as e:
                logger.warning(f"  CP-SAT failed ({e}), greedy fallback")
                # Greedy: add SKUs by per-SKU value contribution until target met.
                target_val = target_frac * float(total_value)
                sku_contribution = defaultdict(float)
                for od in orders_data:
                    sids = od['skus']
                    per_sku = od['value'] / len(sids) if sids else 0
                    for sid in sids:
                        sku_contribution[sid] += per_sku
                sorted_skus = sorted(sku_contribution.keys(), key=lambda s: sku_contribution[s], reverse=True)
                selected = set()
                covered_val = 0.0
                fulfilled_orders = set()
                for sku_id in sorted_skus:
                    selected.add(sku_id)
                    for od in orders_data:
                        on = od['id']
                        if on not in fulfilled_orders and od['skus'].issubset(selected):
                            fulfilled_orders.add(on)
                            covered_val += od['value']
                    if covered_val >= target_val:
                        break
                coverage = covered_val / float(total_value) * 100 if total_value > 0 else 0
            return selected, fulfilled_orders, coverage

        # Причины исключения SKU (кроме selected=True). Заполняются в цикле.
        sku_reason = {}

        # --- Run optimization per business line (двойной прогон) ---
        all_selected = set()
        all_fulfilled_orders = set()
        total_covered_value = Decimal('0')
        total_all_value = Decimal('0')
        total_all_orders = 0
        bl_results = {}
        bl_inputs = {}

        for bl_name, bl_data in cleaned_bl.items():
            # Промежуточная (после min_cut, с выбросами) и финальная (после IQR).
            osk_a, ov_a, oc_a, st_a = _build_orders(bl_data['impls_no_iqr'])
            osk, ov, oc, st = _build_orders(bl_data['impls'])

            total_orders = len(osk)
            total_value = sum(ov.values())
            total_all_value += total_value
            total_all_orders += total_orders

            sku_list = list(st.keys())
            target_frac = float(task.target_coverage) / 100.0

            # Прогон A: без сглаживания.
            orders_data_a = [
                {'id': on, 'skus': sids, 'value': float(ov_a[on])}
                for on, sids in osk_a.items()
            ]
            selected_no_iqr, _f_a, _c_a = _solve(
                orders_data_a, sku_list, float(sum(ov_a.values()) or 1), target_frac)

            # Прогон B: с сглаживанием (очищенная выборка).
            orders_data = [
                {'id': on, 'skus': sids, 'value': float(ov[on])}
                for on, sids in osk.items()
            ]
            selected, fulfilled_orders, coverage = _solve(
                orders_data, sku_list, float(total_value), target_frac)

            # Причины: iqr_cut = вошли в A, но не в B.
            iqr_cut_skus = selected_no_iqr - selected
            for sid in sku_list:
                if sid in selected:
                    sku_reason[sid] = ''  # в матрице
                elif sid in iqr_cut_skus:
                    sku_reason[sid] = REASON_IQR
                else:
                    sku_reason[sid] = REASON_NOT_SELECTED

            logger.info(
                f"  BL '{bl_name}': orders={total_orders}, skus={len(sku_list)}, "
                f"selected={len(selected)}, iqr_cut={len(iqr_cut_skus)}")

            # Keep the line's orders for the significance sweep below.
            bl_inputs[bl_name] = {
                'orders': orders_data,
                'total_value': float(total_value),
                'skus': sku_list,
            }

            # Store results for this business line
            bl_results[bl_name] = {
                'selected': list(selected),
                'fulfilled_orders': len(fulfilled_orders),
                'total_orders': total_orders,
                'coverage': coverage,
                'sku_count': len(selected),
                'total_sku_count': len(st),
            }

            # Merge into global results
            all_selected.update(selected)
            all_fulfilled_orders.update(fulfilled_orders)
            total_covered_value += Decimal(sum(ov[on] for on in fulfilled_orders))

            logger.info(f"  BL '{bl_name}' done: {len(selected)} SKUs, coverage={coverage:.1f}%")

        # Global coverage
        global_coverage = float(total_covered_value) / float(total_all_value) * 100 if total_all_value > 0 else 0

        selected = all_selected
        fulfilled_orders = all_fulfilled_orders
        total_orders = total_all_orders
        coverage = global_coverage

        # --- ABC by division (within each product group, by revenue, ACTIVE only) ---
        # Get revenue per SKU in this division
        sku_revenue_div = defaultdict(Decimal)
        for sale in sales:
            sku_revenue_div[sale.sku_id] += sale.revenue

        # Group SKUs by product_group (only active)
        sku_pg = {}
        active_sku_ids = set()
        for sku in SKU.objects.filter(id__in=sku_revenue_div.keys(), is_active=True).select_related('product_group'):
            pg_name = str(sku.product_group) if sku.product_group else 'Без группы'
            sku_pg[sku.id] = pg_name
            active_sku_ids.add(sku.id)

        # ABC is only computed for ACTIVE assortment. A new product that is also
        # active gets the dedicated "New" class instead of A/B/C, and its revenue
        # is excluded from the cumulative shares so it cannot shift the A/B/C
        # boundaries of the regular articles. A SKU outside the active assortment
        # gets NO class at all (absent from abc_div).
        abc_div = {}
        # Every ACTIVE new product gets "New" — including those with no revenue in
        # this division. ABC is revenue-based, but the novelty mark is not.
        active_new_div = SKU.objects.filter(
            id__in=new_products, is_active=True
        ).values_list('id', flat=True)
        for sid in active_new_div:
            abc_div[str(sid)] = 'New'

        pg_groups = defaultdict(list)
        for sid, rev in sku_revenue_div.items():
            if sid not in active_sku_ids:
                continue
            if sid in new_products:
                continue  # already marked "New" above
            pg = sku_pg.get(sid, 'Без группы')
            pg_groups[pg].append((sid, float(rev)))

        for pg, items in pg_groups.items():
            total_pg = sum(r for _, r in items) or 1
            cumulative = 0
            for sid, rev in sorted(items, key=lambda x: -x[1]):
                cumulative += rev
                abc_div[str(sid)] = abc_class(cumulative / total_pg * 100, abc_a, abc_b)

        # --- ABC by company (within each product group, across all divisions, ACTIVE only) ---
        # OPTIMIZED: SQL aggregation instead of loading all 299K+ rows into Python.
        # Equivalent: SUM(revenue) per SKU, filtered to active SKUs only.
        # Measured: 12.40s → 0.07s, 299475 rows → 4187 rows (98.6% reduction).
        comp_revenue = dict(
            SalesHistory.objects.filter(sku__is_active=True)
            .values('sku_id')
            .annotate(total=Sum('revenue'))
            .values_list('sku_id', 'total')
        )
        # comp_active: all SKUs with revenue (already filtered to active in SQL)
        comp_active = set(comp_revenue.keys())

        # At the COMPANY level a novelty is defined by the sales start date from
        # the ENS export, NOT by the first stock movement: a SKU is new when
        # fewer than `new_months` months have passed between start_of_sales_date
        # and the period end. An empty date means a regular SKU.
        comp_new_ids = set()
        if date_to:
            _sos_cutoff = date_to - relativedelta(months=new_months)
            comp_new_ids = set(
                SKU.objects.filter(id__in=comp_revenue.keys(),
                                   start_of_sales_date__gt=_sos_cutoff)
                .values_list('id', flat=True)
            )

        # Group by product_group (active only); new products get "New" and are
        # excluded from the A/B/C cumulative shares (same rule as the division level).
        # Product-group names for company-wide SKUs are resolved with their own
        # query — sku_pg only covers SKUs that sold in THIS division.
        abc_comp = {}
        for sid in comp_new_ids:
            abc_comp[str(sid)] = 'New'

        comp_pg_names = {}
        for _s in SKU.objects.filter(id__in=set(comp_revenue.keys()) - comp_new_ids).select_related('product_group'):
            comp_pg_names[_s.id] = str(_s.product_group) if _s.product_group else 'Без группы'

        comp_pg_groups = defaultdict(list)
        for sid, rev in comp_revenue.items():
            if sid in comp_new_ids:
                continue  # already marked "New" above
            pg = comp_pg_names.get(sid, 'Без группы')
            comp_pg_groups[pg].append((sid, float(rev)))

        for pg, items in comp_pg_groups.items():
            total_pg = sum(r for _, r in items) or 1
            cumulative = 0
            for sid, rev in sorted(items, key=lambda x: -x[1]):
                cumulative += rev
                abc_comp[str(sid)] = abc_class(cumulative / total_pg * 100, abc_a, abc_b)

        # --- Order count & customer count per SKU (across all business lines) ---
        sku_order_cnt = defaultdict(int)
        sku_client_cnt = defaultdict(set)
        for bl_name, bl_sales_list in bl_sales.items():
            for sale in bl_sales_list:
                sku_order_cnt[sale.sku_id] += 1
                sku_client_cnt[sale.sku_id].add(sale.client_code)

        order_counts = {str(k): v for k, v in sku_order_cnt.items()}
        client_counts = {str(k): len(v) for k, v in sku_client_cnt.items()}

        # --- Save results ---
        # new_products, first_stock_dates, history_start are computed above
        # (before the optimization loop) so they can also be used to exclude
        # new products from orders when include_new=False.
        # ALL SKUs from sales (not just selected ones), plus all SKUs with stock
        # over the entire loaded period, plus all active SKUs regardless of
        # whether they have sales or stock in this division.
        all_sku_ids = set()
        for bl_name, bl_sales_list in bl_sales.items():
            for sale in bl_sales_list:
                all_sku_ids.add(sale.sku_id)
        from apps.stock.models import StockLevel as _StockLevel
        if _use_head:
            all_sku_ids.update(
                _StockLevel.objects.filter(division__in=_head_divs)
                .values_list('sku_id', flat=True)
            )
        else:
            all_sku_ids.update(
                _StockLevel.objects.filter(division=task.division)
                .values_list('sku_id', flat=True)
            )
        from apps.nomenclature.models import SKU as _SKU
        all_sku_ids.update(
            _SKU.objects.filter(is_active=True).values_list('id', flat=True)
        )

        # Compute revenue per SKU from all business lines
        sku_revenue_all = defaultdict(Decimal)
        for bl_name, bl_sales_list in bl_sales.items():
            for sale in bl_sales_list:
                sku_revenue_all[sale.sku_id] += sale.revenue
        
        items_to_create = []
        for sku_id in all_sku_ids:
            is_in = sku_id in selected
            items_to_create.append(AssortmentStandard(
                task=task, sku_id=sku_id,
                demand_value=sku_revenue_all.get(sku_id, 0),
                demand_share=0,
                is_new=sku_id in new_products,
                # Carry the ABC class here as well. This table is rebuilt from
                # scratch on every optimization run, so omitting the field resets
                # it to '' and the norms document loses every class until the
                # norms are recalculated. abc_div is computed above, before this
                # block, and covers the active assortment only.
                abc_div=abc_div.get(str(sku_id), ''),
            ))
        with transaction.atomic():
            AssortmentStandard.objects.filter(task=task).delete()
            AssortmentStandard.objects.bulk_create(items_to_create)

            # Persist the optimization result as the single source of truth for the
            # matrix (initial calculation == auto selection; corrections are applied
            # later via task_save_corrections). AssortmentStandard only references it.
            AssortmentResultItem.objects.filter(task=task).delete()

            # Core significance, computed here rather than as a separate run: the
            # order data for every business line is already in memory, so the twelve
            # CP-SAT passes cost no extra queries and no second walk over the sales
            # rows. The threshold is then written on the row as it is created, so the
            # field is populated by the same bulk_create rather than by a second pass
            # over the whole table.
            from .significance import compute_significance, significance_summary
            from .local_demand import compute_local_demand_index

            sig_entry, sig_trace = compute_significance(
                bl_inputs,
                base_target=float(task.target_coverage or 95),
                timeout=120,
            )
            sig_base = int(round(float(task.target_coverage or 95)))
            sig_summary = significance_summary(sig_entry)
            logger.info('Task %s significance: %d/%d scored, bands=%s',
                        task_id, sig_summary['scored'], len(all_sku_ids),
                        sig_summary['bands'])

            # Local demand index: division vs group, within same series+group+size
            ldi_entry = compute_local_demand_index(
                division=task.division,
                date_from=date_from,
                date_to=date_to,
                channels=channels,
                use_head_division=_use_head,
            )
            logger.info('Task %s local demand index: %d SKUs scored',
                        task_id, sum(1 for v in ldi_entry.values() if v is not None))

            ari_to_create = []
            # Snapshot of the active assortment at calculation time. Read once
            # (one query) and stored on every row, so the document keeps the
            # count it was calculated with even after the nomenclature changes.
            active_now = set(
                _SKU.objects.filter(is_active=True).values_list('id', flat=True)
            )
            for sku_id in all_sku_ids:
                is_in = sku_id in selected
                threshold = sig_entry.get(sku_id)
                ldi = ldi_entry.get(sku_id)
                # Причина исключения (пусто, если SKU в матрице). Приоритет:
                #   в матрице -> sku_reason (iqr_cut/not_selected) -> cleaning_reasons
                #   (inactive/min_cut/new_cut) -> SKU без продаж в подразделении.
                if is_in:
                    reason = ''
                elif sku_id in sku_reason:
                    reason = sku_reason[sku_id]
                elif sku_id in cleaning_reasons:
                    reason = cleaning_reasons[sku_id]
                elif sku_id not in active_now:
                    reason = REASON_INACTIVE
                elif cleaning_stats.get('min_sales_count', 0) > 0:
                    reason = REASON_MIN
                else:
                    reason = REASON_NOT_SELECTED
                ari_to_create.append(AssortmentResultItem(
                    task=task, sku_id=sku_id,
                    selected=is_in,
                    auto_selected=is_in,
                    demand_value=sku_revenue_all.get(sku_id, 0),
                    comment='',
                    core_significance=threshold,
                    core_significance_base=sig_base if threshold is not None else None,
                    local_demand_index=ldi,
                    is_active_assortment=sku_id in active_now,
                    exclusion_reason=reason,
                ))
            AssortmentResultItem.objects.bulk_create(ari_to_create)

        # Link each AssortmentStandard row to its SSOT result item (by sku).
        ari_by_sku = {it.sku_id: it.id for it in AssortmentResultItem.objects.filter(task=task)}
        for std in AssortmentStandard.objects.filter(task=task):
            rid = ari_by_sku.get(std.sku_id)
            if rid and std.result_item_id != rid:
                std.result_item_id = rid
                std.save(update_fields=['result_item_id'])

        total_demand = sum(item.demand_value for item in task.standards.all())
        if total_demand > 0:
            for item in task.standards.all():
                item.demand_share = float(item.demand_value / total_demand * 100)
                item.save(update_fields=['demand_share'])

        result = {
            'status': 'completed',
            'selected_skus': list(selected),
            'sku_count': len(selected),
            'total_sku_count': len(all_sku_ids),
            'coverage': coverage,
            'fulfilled_orders': len(fulfilled_orders),
            'total_orders': total_orders,
            'abc_div': abc_div,
            'abc_comp': abc_comp,
            'order_counts': order_counts,
            'client_counts': client_counts,
            'new_products': list(new_products),
            'new_products_count': len(new_products),
            'include_new': include_new,
            'first_stock_dates': {str(k): str(v) for k, v in first_stock_dates.items()},
            'history_start': str(history_start) if history_start else None,
            'date_from': str(date_from) if date_from else None,
            'date_to': str(date_to) if date_to else None,
            'cutoff_date': str(cutoff_date),
            'business_lines': bl_results,
            'core_significance': sig_summary,
            'core_significance_stages': sig_trace,
            'data_cleaning': cleaning_stats,
        }

        task.status = 'completed'
        task.completed_at = timezone.now()
        task.result = result
        task.save()

        calc_run.status = 'completed'
        calc_run.completed_at = timezone.now()
        calc_run.summary = result
        calc_run.save()

        logger.info(f"Task {task_id} done: {len(selected)}/{len(all_sku_ids)} SKUs, coverage={coverage:.1f}%")

    except Exception as e:
        task.status = 'failed'
        task.result = {'error': str(e)}
        task.save()
        try:
            calc_run.status = 'failed'
            calc_run.error_message = str(e)
            calc_run.save()
        except Exception:
            pass
        logger.error(f"Task {task_id} failed: {e}")
        raise
