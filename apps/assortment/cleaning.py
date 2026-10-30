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


def _upper_fence(volumes, k):
    """Верхняя граница IQR: Q3 + k * (Q3 - Q1)."""
    q1, _q2, q3 = statistics.quantiles(volumes, n=4, method='inclusive')
    return q3 + k * (q3 - q1)


def clean_for_optimization(sales, min_sales_count, iqr_k):
    """Построить очищенную выборку реализаций, сгруппированную по направлениям.

    Args:
        sales: итерируемый набор строк SalesHistory (уже отфильтрован по
            подразделению/периоду/каналам), с select_related('sku', 'sku__business_line').
        min_sales_count: порог числа реализаций артикула (0 = выкл).
        iqr_k: коэффициент IQR (0 = выкл).

    Returns:
        by_bl: {business_line: {'impls': [impl, ...], 'skus': set}}
            impl = {'order', 'sku', 'qty', 'revenue', 'profit', 'clients',
                    'is_active', 'discontinued'}
        stats: {'min_sales_excluded', 'outliers_removed', 'implementations',
                'skus', 'min_sales_count', 'iqr_k'}
    """
    min_count = float(min_sales_count or 0)
    k = float(iqr_k or 0)
    iqr_on = k > 0

    # IQR активен => порог min_sales_count не меньше 2 (см. ТЗ).
    eff_min = min_count
    if iqr_on and eff_min < 2:
        eff_min = 2.0

    # 1. Объединить строки отгрузки в одну реализацию на (направление, заказ, артикул).
    impl = {}  # (bl, order, sku) -> aggregate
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

    # 3. IQR на оставшихся реализациях, отдельно по каждому артикулу.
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

    # 4. Собрать очищенные реализации по направлениям.
    by_bl = defaultdict(lambda: {'impls': [], 'skus': set()})
    outliers_removed = 0
    for (bl, order, sku), agg in impl.items():
        if sku not in passing or (bl, order, sku) in outlier_keys:
            if (bl, order, sku) in outlier_keys:
                outliers_removed += 1
            continue
        by_bl[bl]['impls'].append({
            'order': order,
            'sku': sku,
            'qty': agg['qty'],
            'revenue': agg['revenue'],
            'profit': agg['profit'],
            'clients': agg['clients'],
            'is_active': agg['is_active'],
            'discontinued': agg['discontinued'],
        })
        by_bl[bl]['skus'].add(sku)

    stats = {
        'min_sales_excluded': min_excluded,
        'outliers_removed': outliers_removed,
        'implementations': sum(len(v['impls']) for v in by_bl.values()),
        'skus': len(passing),
        'min_sales_count': eff_min,
        'iqr_k': k,
    }
    logger.info(
        'data cleaning: min_sales_count=%s excluded=%d, iqr_k=%s outliers=%d, '
        'impls=%d skus=%d',
        eff_min, min_excluded, k, outliers_removed,
        stats['implementations'], len(passing),
    )
    return by_bl, stats
