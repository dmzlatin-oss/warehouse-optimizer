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
