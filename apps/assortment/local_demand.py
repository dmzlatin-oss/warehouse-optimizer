"""Local demand index: division sales vs group-of-companies sales.

What the field answers
---------------------
For each SKU, how strongly does it sell in the selected division compared to the
same SKU across the whole group of companies?

The comparison is made WITHIN the same combination of (series, product_group, size).
This removes the structural difference: a SKU that is naturally small in its series
should not look "weak" just because the division's whole series is small.

    share_in_division = revenue(SKU, division) / revenue(all SKUs in the same
                                                  series+group+size, division)
    share_in_group    = revenue(SKU, group)    / revenue(all SKUs in the same
                                                  series+group+size, group)
    index             = share_in_division / share_in_group

Interpretation
--------------
    index = 1.0  — division sells this SKU exactly like the group average
    index > 1.0  — division sells this SKU better than average (local speciality)
    index < 1.0  — division sells this SKU worse than average

Null values
-----------
null is stored when the SKU has no sales in the division but HAS sales in the
group (rendered as a dash, dark-red background — a bad indicator: the SKU exists
in the group but does not sell here at all).

A second null case: SKU has no sales in the group at all (rendered as a dash, no
colour — there is nothing to compare against).
"""
from __future__ import annotations

import logging
from collections import defaultdict
from decimal import Decimal

logger = logging.getLogger(__name__)


def compute_local_demand_index(division, date_from=None, date_to=None,
                               channels=None, sales_queryset=None,
                               use_head_division=False):
    """Compute local demand index per SKU.

    Args:
        division: the division name (string) selected in the document.
        date_from / date_to: date range filters (date objects or None).
        channels: list of channel names to include (None = all).
        sales_queryset: optional pre-filtered queryset. When None, the function
            queries SalesHistory itself.

    Returns:
        {sku_id: Decimal index or None}
    """
    from apps.sales.models import SalesHistory
    from apps.nomenclature.models import SKU

    qs = sales_queryset if sales_queryset is not None else SalesHistory.objects.all()

    # Filter by division for the division-level shares
    if use_head_division:
        div_qs = qs.filter(warehouse__head_division=division)
    else:
        div_qs = qs.filter(warehouse__division=division)

    if date_from:
        div_qs = div_qs.filter(date__gte=date_from)
        qs = qs.filter(date__gte=date_from)
    if date_to:
        div_qs = div_qs.filter(date__lte=date_to)
        qs = qs.filter(date__lte=date_to)
    if channels:
        div_qs = div_qs.filter(channel__in=channels)
        qs = qs.filter(channel__in=channels)

    # Annotate each sale with the grouping key (series, group, size)
    # We need sku.series, sku.product_group, sku.size
    # Use values() + annotate() for efficiency
    from django.db.models import Sum, F, Value, CharField
    from django.db.models.functions import Coalesce, NullIf

    # Division-level: revenue per (sku_id, series, group, size)
    div_data = (
        div_qs
        .values(
            'sku_id',
            series=Coalesce(F('sku__series'), Value('')),
            grp=Coalesce(F('sku__product_group__name'), Value('')),
            size=Coalesce(F('sku__size'), Value('')),
        )
        .annotate(revenue=Sum('revenue'))
    )

    # Group-level: same but across ALL divisions
    group_data = (
        qs
        .values(
            'sku_id',
            series=Coalesce(F('sku__series'), Value('')),
            grp=Coalesce(F('sku__product_group__name'), Value('')),
            size=Coalesce(F('sku__size'), Value('')),
        )
        .annotate(revenue=Sum('revenue'))
    )

    # Build lookup: (series, grp, size) -> total revenue per level
    div_totals = defaultdict(Decimal)
    div_sku_rev = {}  # (series, grp, size, sku_id) -> revenue
    for row in div_data:
        key = (row['series'], row['grp'], row['size'])
        rev = Decimal(str(row['revenue'] or 0))
        div_totals[key] += rev
        div_sku_rev[(key, row['sku_id'])] = rev

    group_totals = defaultdict(Decimal)
    group_sku_rev = {}  # (series, grp, size, sku_id) -> revenue
    for row in group_data:
        key = (row['series'], row['grp'], row['size'])
        rev = Decimal(str(row['revenue'] or 0))
        group_totals[key] += rev
        group_sku_rev[(key, row['sku_id'])] = rev

    # All SKU IDs from either level
    all_keys_skus = set()
    for (key, sku_id) in div_sku_rev:
        all_keys_skus.add((key, sku_id))
    for (key, sku_id) in group_sku_rev:
        all_keys_skus.add((key, sku_id))

    result = {}
    for (key, sku_id) in all_keys_skus:
        d_total = div_totals.get(key, Decimal(0))
        g_total = group_totals.get(key, Decimal(0))
        d_rev = div_sku_rev.get((key, sku_id), Decimal(0))
        g_rev = group_sku_rev.get((key, sku_id), Decimal(0))

        if g_total <= 0:
            # No group sales at all — nothing to compare
            result[sku_id] = None
        elif d_total <= 0 or d_rev <= 0:
            # Has group sales but no division sales — bad indicator
            result[sku_id] = None
        else:
            share_div = d_rev / d_total
            share_grp = g_rev / g_total
            if share_grp <= 0:
                result[sku_id] = None
            else:
                result[sku_id] = share_div / share_grp

    logger.info(
        'Local demand index: %d SKUs scored, division=%s',
        sum(1 for v in result.values() if v is not None),
        division,
    )
    return result
