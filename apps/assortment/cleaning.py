"""Статистическая очистка выборки продаж перед CP-SAT оптимизацией матрицы.

Два независимых фильтра применяются к выборке спроса на уровне реализаций.
Реализация = один заказ × один артикул; строки одной отгрузки (разбитые на
несколько строк выгрузки) сначала объединяются, а их объём/выручка/прибыль
суммируются, чтобы одна отгрузка не считалась несколькими независимыми продажами.

Фильтр № 1 — минимальное количество продаж (min_sales_count).
    Артикул, у которого число независимых продаж (реализаций, т.е. distinct
    заказов) за период меньше порога, полностью исключается из матрицы — он
    не участвует ни в заказах, ни в расчёте оптимизации. Значение 0 отключает
    фильтр. Значение по умолчанию 1.5 (т.е. требуются >= 2 реализации).

Фильтр № 2 — верхний межквартильный размах (IQR).
    Для каждого оставшегося артикула объём каждой реализации проверяется по
    верхней границе
        upper_bound = Q3 + k * (Q3 - Q1).
    Реализации с объёмом строго выше границы убираются из аналитической
    выборки (их объём, выручка и прибыль больше не участвуют в оптимизации).
    Логарифмирование и нижняя граница не используются. Коэффициент k по
    умолчанию 1.5.

Порядок: сначала min_sales_count (отсекает целые артикулы), затем IQR на
оставшихся реализациях.

Исходные данные не изменяются. Очищенная выборка каждый раз строится заново из
строк SalesHistory, поэтому расчёт воспроизводим, а повторное применение
очистки физически невозможно (нет состояния, которое накапливалось бы между
запусками).
"""
from __future__ import annotations

import logging
import statistics
from collections import defaultdict

logger = logging.getLogger(__name__)

# Значения по умолчанию (используются, если параметр не задан в задаче).
DEFAULT_MIN_SALES_COUNT = 1.5
DEFAULT_IQR_K = 1.5

# Категории причин исключения артикула из матрицы (порядок = приоритет).
REASON_INACTIVE = 'inactive'      # не активный / снятый с производства
REASON_MIN = 'min_cut'            # число реализаций < min_sales_count
REASON_IQR = 'iqr_cut'            # исключён именно сглаживанием
REASON_NEW = 'new_cut'            # активная новинка при include_new=False
REASON_NOT_SELECTED = 'not_selected'  # прошёл отборы, но не выбран оптимизатором

# Показатели, по которым разбиваются отсечённые объёмы.
METRICS = ('revenue', 'profit', 'qty', 'orders')


def _upper_fence(volumes, k):
    """Верхняя граница IQR: Q3 + k * (Q3 - Q1)."""
    q1, _q2, q3 = statistics.quantiles(volumes, n=4, method='inclusive')
    return q3 + k * (q3 - q1)


def _blank_totals():
    """Пустой набор сумм по показателям."""
    return {m: 0.0 for m in METRICS}


def _acc(dst, agg):
    """Накопить объёмы реализации в dst (показатели + число заказов)."""
    dst['revenue'] += agg['revenue']
    dst['profit'] += agg['profit']
    dst['qty'] += agg['qty']
    dst['orders'] += 1


def _impl_row(order, sku, agg, clients):
    return {
        'order': order, 'sku': sku, 'qty': agg['qty'],
        'revenue': agg['revenue'], 'profit': agg['profit'],
        'clients': clients, 'is_active': agg['is_active'],
        'discontinued': agg['discontinued'],
    }


def clean_for_optimization(sales, min_sales_count, iqr_k, include_new=True,
                           new_products=None):
    """Построить выборки реализаций и разложить отсечения по причинам.

    Args:
        sales: итерируемый набор строк SalesHistory (уже отфильтрован по
            подразделению/периоду/каналам), с select_related('sku', 'sku__business_line').
        min_sales_count: порог числа реализаций артикула (0 = выкл).
        iqr_k: коэффициент IQR (0 = выкл).
        include_new: учитывать ли новинки в матрице.
        new_products: set sku_id новинок (для категории new_cut).

    Returns:
        by_bl: {business_line: {
            'impls': [impl, ...],          # финальная очищенная выборка (после IQR)
            'impls_no_iqr': [impl, ...],   # промежуточная (после min_cut, с выбросами)
            'skus': set,                   # SKU в финальной выборке
        }}
        reasons: {sku_id: reason_str | None}  # None = прошёл в матрицу
        stats: {
            'min_sales_excluded', 'outliers_removed', 'implementations',
            'skus', 'min_sales_count', 'iqr_k',
            'by_bl_totals': {bl: {'kept': {...}, 'inactive': {...},
                                  'min_cut': {...}, 'iqr_cut_kept': {...},
                                  'iqr_cut_excluded': {...}, 'new_cut': {...}}},
        }
    """
    min_count = float(min_sales_count or 0)
    k = float(iqr_k or 0)
    iqr_on = k > 0
    new_products = set(new_products or [])

    # IQR активен => порог min_sales_count не меньше 2 (см. ТЗ).
    eff_min = min_count
    if iqr_on and eff_min < 2:
        eff_min = 2.0

    # 1. Объединить строки отгрузки в одну реализацию на (направление, заказ, артикул).
    impl = {}  # (bl, order, sku) -> aggregate
    sku_active = {}  # sku -> is_active (из первой реализации)
    for s in sales:
        bl = str(s.sku.business_line) if s.sku.business_line else 'Без направления'
        key = (bl, s.order_number, s.sku_id)
        agg = impl.get(key)
        if agg is None:
            agg = {
                'qty': 0.0, 'revenue': 0.0, 'profit': 0.0,
                'clients': set(),
                'is_active': bool(s.sku.is_active),
                'discontinued': bool(s.sku.discontinued),
            }
            impl[key] = agg
        agg['qty'] += float(s.quantity or 0)
        agg['revenue'] += float(s.revenue or 0)
        agg['profit'] += float(s.gross_profit or 0)
        agg['clients'].add(s.client_code)
        if s.sku_id not in sku_active:
            sku_active[s.sku_id] = bool(s.sku.is_active)

    # 2. Посчитать число реализаций на артикул и применить min_sales_count.
    sku_impl_count = defaultdict(int)
    for (_bl, _order, sku) in impl:
        sku_impl_count[sku] += 1

    passing = (
        set(sku_impl_count)
        if eff_min <= 0
        else {sku for sku, c in sku_impl_count.items() if c >= eff_min}
    )
    min_excluded = len(sku_impl_count) - len(passing)
    min_excluded_skus = set(sku_impl_count) - passing

    # 3. IQR на оставшихся реализациях, отдельно по каждому артикулу.
    #    Убираем ТОЛЬКО выбросные реализации (key), артикул сохраняется, если у
    #    него остались нормальные отгрузки. Причина iqr_cut НЕ присваивается здесь —
    #    её определяет двойной прогон CP-SAT в tasks.py (прогон A с выбросами vs
    #    прогон B без них): артикул получает iqr_cut, только если реально потерялся
    #    из-за сглаживания. Здесь строим две выборки.
    impl_by_sku = defaultdict(list)
    for key in impl:
        sku = key[2]
        if sku in passing:
            impl_by_sku[sku].append(key)

    outlier_keys = set()
    if iqr_on:
        for sku, keys in impl_by_sku.items():
            volumes = [impl[k_]['qty'] for k_ in keys]
            if len(volumes) < 2:
                continue  # квартили не построить
            ub = _upper_fence(volumes, k)
            for key in keys:
                if impl[key]['qty'] > ub:
                    outlier_keys.add(key)

    # 4. Разложить SKU по причинам (приоритет: inactive > min > new).
    #    iqr_cut определяется CP-SAT (двойной прогон), здесь его нет.
    reasons = {}
    for sku in sku_impl_count:
        if not sku_active.get(sku, False):
            reasons[sku] = REASON_INACTIVE
        elif sku in min_excluded_skus:
            reasons[sku] = REASON_MIN
        elif not include_new and sku in new_products:
            reasons[sku] = REASON_NEW
        else:
            reasons[sku] = None  # кандидат в матрицу (финальная причина — CP-SAT)

    # 5. Собрать выборки.
    #    impls_no_iqr (прогон A): все passing SKU, все реализации (с выбросами).
    #    impls (прогон B): passing SKU, выбросные реализации убраны. Артикул, у
    #    которого все реализации были выбросами, в impls не попадает (его нет в
    #    skus) — CP-SAT пометит его iqr_cut.
    by_bl = defaultdict(lambda: {'impls': [], 'impls_no_iqr': [], 'skus': set()})
    for (bl, order, sku), agg in impl.items():
        reason = reasons.get(sku)
        if reason is not None:
            continue  # inactive / min_cut / new_cut — не в матрице
        row = _impl_row(order, sku, agg, agg['clients'])
        by_bl[bl]['impls_no_iqr'].append(row)
        if (bl, order, sku) not in outlier_keys:
            by_bl[bl]['impls'].append(row)
            by_bl[bl]['skus'].add(sku)

    # 6. Подсчитать отсечённые объёмы по причинам, сгруппированные по BL и PG.
    #    orders — число DISTINCT заказов (не реализаций), чтобы метрика "заказы"
    #    совпадала по смыслу с покрытием (distinct order_number).
    _cats = ('kept', 'inactive', 'min_cut', 'iqr_cut_kept', 'iqr_cut_excluded', 'new_cut')

    def _new_totals():
        return {cat: {**_blank_totals(), 'orders': set()} for cat in _cats}

    bl_totals = defaultdict(_new_totals)
    pg_totals = defaultdict(_new_totals)
    # Названия товарных групп подгружаем один раз по всем SKU из выборки.
    from apps.nomenclature.models import SKU as _SKU
    sku_pg_names = dict(
        _SKU.objects.filter(id__in=sku_active).values_list('id', 'product_group__name')
    )

    # kept — SKU, прошедшие в матрицу (финальная выборка, без выбросов)
    for bl, data in by_bl.items():
        for row in data['impls']:
            pg = sku_pg_names.get(row['sku'], 'Без группы')
            for tgt in (bl_totals[bl]['kept'], pg_totals[pg]['kept']):
                tgt['revenue'] += row['revenue']
                tgt['profit'] += row['profit']
                tgt['qty'] += row['qty']
                tgt['orders'].add(row['order'])
    # iqr_cut (объём) — выбросные реализации (outlier_keys). Разбиваем на
    # две категории: артикул попал в матрицу (reason is None) vs не попал
    # (inactive / min_cut / new_cut). SKU с выбросами остаются в матрице
    # (причина None), но их разовые крупные отгрузки не доходят до CP-SAT.
    for key in outlier_keys:
        bl, order, sku = key
        agg = impl[key]
        pg = sku_pg_names.get(sku, 'Без группы')
        reason = reasons.get(sku)
        cat = 'iqr_cut_kept' if reason is None else 'iqr_cut_excluded'
        for tgt in (bl_totals[bl][cat], pg_totals[pg][cat]):
            tgt['revenue'] += agg['revenue']
            tgt['profit'] += agg['profit']
            tgt['qty'] += agg['qty']
            tgt['orders'].add(order)
    # остальные отсечения — по всем реализациям SKU с причиной (inactive/min/new)
    for (bl, order, sku), agg in impl.items():
        reason = reasons.get(sku)
        if reason in (None, REASON_IQR):
            continue  # в матрице или уже посчитан как выброс
        pg = sku_pg_names.get(sku, 'Без группы')
        for tgt in (bl_totals[bl][reason], pg_totals[pg][reason]):
            tgt['revenue'] += agg['revenue']
            tgt['profit'] += agg['profit']
            tgt['qty'] += agg['qty']
            tgt['orders'].add(order)

    def _finalize(totals):
        return {
            key: {cat: {**v, 'orders': len(v['orders'])} for cat, v in cats.items()}
            for key, cats in totals.items()
        }

    stats = {
        'min_sales_excluded': min_excluded,
        'outliers_removed': len(outlier_keys),
        'outlier_keys': sorted([list(k) for k in outlier_keys]),
        'implementations': sum(len(v['impls']) for v in by_bl.values()),
        'skus': sum(len(v['skus']) for v in by_bl.values()),
        'min_sales_count': eff_min,
        'iqr_k': k,
        'by_bl_totals': _finalize(bl_totals),
        'by_pg_totals': _finalize(pg_totals),
    }
    # kept orders (distinct order_numbers, которые дошли до CP-SAT — без выбросов).
    # Нужны API страницы результатов, чтобы считать покрытие по тем же заказам,
    # что и CP-SAT, иначе проценты не совпадают с целевым показателем.
    kept_order_numbers = set()
    for bl, data in by_bl.items():
        for row in data['impls']:
            kept_order_numbers.add(row['order'])
    stats['kept_order_numbers'] = sorted(kept_order_numbers)
    logger.info(
        'data cleaning: min_sales_count=%s excluded=%d, iqr_k=%s outliers=%d, '
        'impls=%d skus=%d',
        eff_min, min_excluded, k, len(outlier_keys),
        stats['implementations'], stats['skus'],
    )
    return by_bl, {'reasons': reasons, 'stats': stats}
