"""
Safety Stock calculation module.

Implements parametric and empirical methods as described in:
"Методология расчета нормативов хранения.docx"

Parametric method: SS = Z × σ_day × √LT
Empirical method: sliding windows, quantile-based
"""
import numpy as np
from scipy import stats
from typing import List, Dict, Optional
import logging

logger = logging.getLogger(__name__)


def clean_sales_by_tukey_upper_median(daily_sales: dict, k: float = 3.0) -> dict:
    """
    Clean outlier daily sales using Tukey's upper fence (replace by median).

    Only the UPPER fence is applied. All non-zero daily sales are rank-sorted;
    Q1 and Q3 are computed with nearest-rank, IQR = Q3 - Q1, upper fence =
    Q3 + k*IQR. Any day above the upper fence is replaced with the MEDIAN of
    all non-zero days. Lower tail (zeros / quiet days) is left untouched.

    Args:
        daily_sales: {date_str: quantity} — sales by day
        k: Tukey fence coefficient (default 3.0)

    Returns:
        Cleaned dict with same structure
    """
    if not daily_sales:
        return daily_sales

    values = [v for v in daily_sales.values() if v > 0]
    if not values:
        return daily_sales

    def nearest_rank(p, n):
        # p in [0, 100], n elements
        rank = int(round((p / 100.0) * (n - 1)))
        rank = max(0, min(n - 1, rank))
        return float(sorted(values)[rank])

    q1 = nearest_rank(25.0, len(values))
    q3 = nearest_rank(75.0, len(values))
    iqr = q3 - q1
    upper_fence = q3 + k * iqr
    median = float(np.median(values))

    cleaned = {}
    for date, qty in daily_sales.items():
        if qty <= 0:
            cleaned[date] = qty
        elif qty > upper_fence:
            cleaned[date] = median   # replace by median, not by the fence
        else:
            cleaned[date] = qty

    return cleaned


def _inclusive_upper_fence(values, k):
    """Upper Tukey fence with inclusive quartiles (same as assortment cleaning)."""
    vals = [float(v) for v in values]
    if len(vals) < 2:
        return float('inf')
    import statistics as _statistics
    q1, _q2, q3 = _statistics.quantiles(vals, n=4, method='inclusive')
    return float(q3 + float(k) * (q3 - q1))


def build_order_implementations(sales_by_sku):
    """
    Aggregate shipment rows to implementations: (order_number, sku).

    Rows of one order spanning several dates are summed and dated by the
    earliest row. Returns {sku_id: [(date_str, qty), ...]} sorted by date.
    Zero/negative rows and rows without an order/date are ignored here;
    they cannot represent an order demand event.
    """
    out = {}
    for sku_id, rows in sales_by_sku.items():
        by_order = {}
        for r in rows:
            if isinstance(r, dict):
                order = r.get('order_number'); qty = r.get('quantity'); date = r.get('date')
            else:
                order = getattr(r, 'order_number', None)
                qty = getattr(r, 'quantity', None)
                date = getattr(r, 'date', None)
            if not order or date is None:
                continue
            try:
                q = float(qty or 0)
            except (TypeError, ValueError):
                continue
            if q <= 0:
                continue
            dstr = str(date)[:10]
            a = by_order.setdefault(str(order), {'qty': 0.0, 'date': dstr})
            a['qty'] += q
            if dstr < a['date']:
                a['date'] = dstr
        items = [(v['date'], float(v['qty'])) for v in by_order.values() if v['qty'] > 0]
        items.sort(key=lambda x: (x[0], x[1]))
        out[sku_id] = items
    return out


def clean_order_implementations(impls_by_sku, k=3.0):
    """
    Remove implementations above the inclusive IQR upper fence.

    This is the same upper-fence rule as assortment cleaning
    (apps.assortment.cleaning._upper_fence), applied per SKU on order
    quantities. Outliers are REMOVED, not replaced by a median/fence value:
    a large order date must not become a synthetic ordinary sale.
    Returns (cleaned_by_sku, removed_by_sku).
    """
    cleaned = {}
    removed = {}
    kf = float(k or 3.0)
    for sku_id, items in impls_by_sku.items():
        vols = [q for _d, q in items]
        if len(vols) < 2 or kf <= 0:
            cleaned[sku_id] = list(items)
            removed[sku_id] = []
            continue
        fence = _inclusive_upper_fence(vols, kf)
        cleaned[sku_id] = [(d, q) for d, q in items if q <= fence]
        removed[sku_id] = [(d, q) for d, q in items if q > fence]
    return cleaned, removed


def _order_working_day(date_str, wds, wd_index):
    """Map an order date onto the contour working calendar.

    Exact working day -> itself. Otherwise the NEXT working day (an order on
    a day the contour does not work is recognised on the next working day),
    or the last working day if the order is after the calendar end. Orders
    before the calendar start map to the first working day. Returns None
    only when the calendar is empty.
    """
    if not wds:
        return None
    if date_str in wd_index:
        return date_str
    # calendar dates are ISO strings, so lexicographic search == chronological
    lo, hi = 0, len(wds) - 1
    found = None
    while lo <= hi:
        mid = (lo + hi) // 2
        if wds[mid] < date_str:
            lo = mid + 1
        else:
            found = wds[mid]
            hi = mid - 1
    return found if found is not None else wds[-1]


def _adi_from_order_dates(items, wds, wd_index):
    """Average interval in working days between order implementations."""
    if not wd_index:
        return 0.0
    if len(items) < 2:
        return float(len(wd_index))
    idx = []
    for d, _q in items:
        mapped = _order_working_day(d, wds, wd_index)
        if mapped is not None:
            idx.append(wd_index[mapped])
    idx = sorted(idx)
    if len(idx) < 2:
        return float(len(wd_index))
    diffs = np.diff(idx)
    diffs = diffs[diffs > 0]
    return float(np.mean(diffs)) if len(diffs) else 0.0


def calculate_safety_stock_orders(impl_items, working_days, lead_time_days,
                                  service_level=0.95, config=None):
    """
    Safety stock from order implementations mapped onto working days.

    impl_items: chronological [(date_str, qty), ...] for ONE sku, already
        cleaned by clean_order_implementations.
    working_days: sorted working-day strings of the TASK division calendar
        (e.g. «Орел») — the timeline of the norm being calculated. Sales may
        come from the whole head division, but they are placed on this
        calendar: an order dated on a non-working day counts on the next
        working day (see _order_working_day).

    The daily series is still needed for the lead-time window: orders are
    placed on their mapped working day, all other working days are 0.
    Empirical SS is therefore the previous daily formula fed with
    order-level quantities; parametric SS uses the same daily sigma.
    CV is computed on order sizes, ADI on working-day gaps between orders
    (same threshold rule as select_safety_stock_method).
    """
    import math as _math
    if config is None:
        config = {}
    sl = float(service_level)
    if sl > 1:
        sl /= 100.0
    sl = min(max(sl, 0.0), 1.0)
    lt = int(lead_time_days)
    wds = list(working_days)
    wd_index = {d: i for i, d in enumerate(wds)}
    items = [(str(d)[:10], float(q)) for d, q in impl_items if float(q) > 0]
    n_orders = len(items)

    daily_map = {}
    for d, q in items:
        mapped = _order_working_day(d, wds, wd_index)
        if mapped is None:
            continue
        daily_map[mapped] = daily_map.get(mapped, 0.0) + q
    daily_series = [daily_map.get(d, 0.0) for d in wds]

    cv = calculate_cv([q for _d, q in items])
    adi = _adi_from_order_dates(items, wds, wd_index)

    cv_thr = config.get('cv_threshold', 0.5)
    adi_thr = config.get('adi_threshold', 7)
    if cv < cv_thr and adi < adi_thr:
        method = 'parametric'
    elif cv >= cv_thr or adi >= adi_thr:
        method = 'empirical'
    else:
        method = 'parametric'

    if n_orders == 0 or not daily_series:
        return {'safety_stock': 0.0, 'method': method, 'cv': float(cv),
                'adi': float(adi), 'n_orders': 0}

    if method == 'parametric':
        if len(daily_series) < 2:
            ss = 0.0
        else:
            ss = max(0.0, float(calculate_z_score(sl) * np.std(daily_series, ddof=1) * _math.sqrt(max(lt, 0))))
    else:
        ss = float(calculate_safety_stock_empirical(daily_series, lt, sl))
    return {'safety_stock': float(ss), 'method': method, 'cv': float(cv),
            'adi': float(adi), 'n_orders': int(n_orders)}


def clean_sales_by_percentile(daily_sales: dict, percentile: float = 95.0) -> dict:
    """
    Clean outlier daily sales using a percentile cap.

    All non-zero daily sales for the SKU are ranked ascending; the value at the
    given percentile (nearest rank — an actual observed daily value, no
    interpolation) becomes the ceiling. Any day above that ceiling is replaced
    with the ceiling value. Lower tail (zeros / quiet days) is left untouched.

    Args:
        daily_sales: {date_str: quantity} — sales by day
        percentile: percentile rank to cap at (default 95.0)

    Returns:
        Cleaned dict with same structure
    """
    if not daily_sales:
        return daily_sales

    values = [v for v in daily_sales.values() if v > 0]
    if not values:
        return daily_sales

    # Nearest-rank percentile: pick the actual observed daily value closest to
    # the requested rank (no linear interpolation) so the cap is a real sale.
    p = max(0.0, min(100.0, float(percentile)))
    rank = int(round((p / 100.0) * (len(values) - 1)))
    rank = max(0, min(len(values) - 1, rank))
    cap = float(sorted(values)[rank])

    cleaned = {}
    for date, qty in daily_sales.items():
        cleaned[date] = cap if qty > cap else qty

    return cleaned


def calculate_cv(demand_history: List[float]) -> float:
    """
    Calculate Coefficient of Variation (CV).
    
    CV = σ / μ, only using days with sales > 0.
    
    Low CV = stable demand
    High CV = variable demand
    """
    # Filter out zero values
    non_zero = [v for v in demand_history if v > 0]
    
    if len(non_zero) < 2:
        return 0.0
    
    mean = np.mean(non_zero)
    if mean == 0:
        return 0.0
    
    std = np.std(non_zero, ddof=1)
    return float(std / mean)


def calculate_cv_daily(daily_sales: dict, working_days: list) -> float:
    """
    Calculate CV from daily sales data, excluding zero-sales days.
    
    daily_sales: {date_str: quantity} — sales by day
    working_days: [date_str, ...] — working days from calendar
    """
    values = [daily_sales.get(d, 0) for d in working_days]
    non_zero = [v for v in values if v > 0]
    
    if len(non_zero) < 2:
        return 0.0
    
    mean = np.mean(non_zero)
    if mean == 0:
        return 0.0
    
    return float(np.std(non_zero, ddof=1) / mean)


def calculate_adi(demand_history: List[float]) -> float:
    """
    Calculate Average Demand Interval (ADI) — monthly version.
    
    ADI = average number of months between sales.
    
    Low ADI = regular demand
    High ADI = intermittent demand
    """
    if len(demand_history) < 2:
        return 0.0
    
    # Find indices where demand > 0
    demand_indices = np.where(np.array(demand_history) > 0)[0]
    
    if len(demand_indices) < 2:
        return len(demand_history)  # No regular demand
    
    # Calculate intervals between demand occurrences
    intervals = np.diff(demand_indices)
    return float(np.mean(intervals))


def calculate_adi_daily(daily_sales: dict, working_days: list) -> float:
    """
    Calculate ADI from daily sales data using working days.
    
    ADI = average number of working days between sales occurrences.
    
    daily_sales: {date_str: quantity} — sales by day
    working_days: [date_str, ...] — working days from calendar (sorted)
    
    Low ADI = regular demand (sales every few days)
    High ADI = intermittent demand (long gaps between sales)
    """
    if len(working_days) < 2:
        return 0.0
    
    # Find indices of working days with sales > 0
    sales_indices = [i for i, d in enumerate(working_days) if daily_sales.get(d, 0) > 0]
    
    if len(sales_indices) < 2:
        return len(working_days)  # No regular demand
    
    # Calculate intervals between sales days (in working days)
    intervals = np.diff(sales_indices)
    return float(np.mean(intervals))


def select_safety_stock_method(
    cv: float,
    adi: float,
    config: Dict = None
) -> str:
    """
    Automatically select safety stock method based on demand characteristics.
    
    Based on Syntetos-Boylan classification:
    - Smooth (CV < threshold, ADI < threshold): parametric
    - Intermittent (CV > threshold, ADI < threshold): parametric or empirical
    - Erratic (CV < threshold, ADI > threshold): empirical
    - Lumpy (CV > threshold, ADI > threshold): empirical
    """
    if config is None:
        config = {}
    
    cv_threshold = config.get('cv_threshold', 0.5)
    adi_threshold = config.get('adi_threshold', 7)
    
    # Smooth demand - use parametric
    if cv < cv_threshold and adi < adi_threshold:
        return 'parametric'
    
    # Lumpy or erratic - use empirical
    if cv >= cv_threshold or adi >= adi_threshold:
        return 'empirical'
    
    # Default to parametric
    return 'parametric'


def calculate_z_score(service_level: float) -> float:
    """Z-score for a service level in (0, 1).

    Clamp to a safe open interval: ppf(0) = -inf and ppf(1) = +inf would
    produce infinite safety stock, so we never pass the boundary values.
    """
    sl = max(1e-6, min(0.999999, float(service_level)))
    return stats.norm.ppf(sl)


def calculate_safety_stock_parametric(
    demand_history: List[float],
    lead_time_days: int,
    service_level: float = 0.95
) -> float:
    """
    Calculate Safety Stock using parametric method.
    
    Formula: SS = Z × σ_day × √LT
    
    Where:
    - Z = Z-score for service level
    - σ_day = standard deviation of daily demand (working days)
    - LT = lead time in days
    
    demand_history: daily sales on working days (includes zeros for days without sales)
    """
    if len(demand_history) < 2:
        return 0.0
    
    z = calculate_z_score(service_level)
    sigma_day = np.std(demand_history, ddof=1)
    
    safety_stock = z * sigma_day * np.sqrt(lead_time_days)
    
    return max(0, safety_stock)


def calculate_safety_stock_empirical(
    demand_history: List[float],
    lead_time_days: int,
    service_level: float = 0.95
) -> float:
    """
    Calculate Safety Stock using empirical method.
    
    Algorithm:
    1. Create sliding windows of length = lead_time_days (working days)
    2. Calculate sum of demand in each window
    3. Find quantile corresponding to service level
    4. SS = Quantile - Mean demand in window
    
    demand_history: daily sales on working days (includes zeros for days without sales)
    """
    
    if len(demand_history) < lead_time_days:
        # Not enough data, use what we have
        if len(demand_history) == 0:
            return 0.0
        window_sums = [np.sum(demand_history)]
    else:
        # Create sliding windows
        window_sums = []
        for i in range(len(demand_history) - lead_time_days + 1):
            window_sum = np.sum(demand_history[i:i + lead_time_days])
            window_sums.append(window_sum)
    
    window_sums = np.array(window_sums)
    
    # Calculate quantile
    quantile = np.percentile(window_sums, service_level * 100)
    mean_demand = np.mean(window_sums)
    
    safety_stock = quantile - mean_demand
    
    return max(0, safety_stock)


def calculate_safety_stock(
    demand_history: List[float],
    lead_time_days: int,
    service_level: float = 0.95,
    method: str = 'auto',
    config: Dict = None
) -> Dict:
    """
    Calculate Safety Stock using specified or auto-selected method.
    
    Returns:
        Dict with keys: 'method', 'safety_stock', 'cv', 'adi'
    """
    if config is None:
        config = {}
    
    # Normalize service_level to a fraction in [0, 1]. Some callers pass a
    # percentage (e.g. 95); both the parametric (z-score) and empirical
    # (percentile) methods expect a fraction, so guard here once.
    if service_level > 1:
        service_level = service_level / 100.0
    service_level = min(max(service_level, 0.0), 1.0)
    
    # Calculate demand characteristics
    cv = calculate_cv(demand_history)
    adi = calculate_adi(demand_history)
    
    # Auto-select method if needed
    if method == 'auto':
        method = select_safety_stock_method(cv, adi, config)
    
    # Calculate safety stock
    if method == 'parametric':
        safety_stock = calculate_safety_stock_parametric(
            demand_history, lead_time_days, service_level
        )
    elif method == 'empirical':
        safety_stock = calculate_safety_stock_empirical(
            demand_history, lead_time_days, service_level
        )
    else:
        raise ValueError(f"Unknown method: {method}")
    
    return {
        'method': method,
        'safety_stock': safety_stock,
        'cv': cv,
        'adi': adi,
    }
