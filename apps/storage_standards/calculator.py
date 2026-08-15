"""
Storage Standards calculation module.

Calculates:
- Reorder Point (ROP)
- Maximum Stock Level
- Rounded Maximum Stock

Based on: "Методология расчета нормативов хранения.docx"
"""
import numpy as np
from math import ceil
from typing import Dict, List
import logging

logger = logging.getLogger(__name__)


def calculate_reorder_point(
    forecast: List[float],
    lead_time_days: int,
    safety_stock: float
) -> float:
    """
    Calculate Reorder Point (ROP).
    
    Formula: ROP = Forecast(LT) + Safety Stock
    
    Where:
    - Forecast(LT) = sum of forecast for lead time period
    - Safety Stock = calculated safety stock
    """
    # Sum forecast for lead time period
    # forecast is monthly, need to convert to daily
    # Assuming 30 days per month
    daily_forecast = np.array(forecast) / 30
    
    # Take first lead_time_days of daily forecast
    forecast_lt = np.sum(daily_forecast[:lead_time_days])
    
    rop = forecast_lt + safety_stock
    return max(0, rop)


def calculate_max_stock(
    forecast: List[float],
    safety_stock: float,
    coverage_period_days: int
) -> float:
    """
    Calculate Maximum Stock Level.
    
    Formula: Max Stock = Safety Stock + Forecast(coverage_period)
    
    If coverage period > 90 days (3 months), use month 3 forecast
    for months 4+.
    """
    # Convert coverage period to months
    coverage_months = coverage_period_days / 30
    
    # Extend forecast if needed (use month 3 for months 4+)
    extended_forecast = list(forecast)
    while len(extended_forecast) < coverage_months:
        if len(forecast) >= 3:
            extended_forecast.append(forecast[2])
        elif len(forecast) > 0:
            extended_forecast.append(forecast[-1])
        else:
            extended_forecast.append(0)
    
    # Calculate forecast for coverage period
    total_forecast = 0
    remaining_days = coverage_period_days
    
    for i, month_forecast in enumerate(extended_forecast):
        if remaining_days <= 0:
            break
        
        days_in_month = min(30, remaining_days)
        daily_forecast = month_forecast / 30
        total_forecast += daily_forecast * days_in_month
        remaining_days -= days_in_month
    
    max_stock = safety_stock + total_forecast
    return max(0, max_stock)


def round_to_package(max_stock: float, package_size: float) -> float:
    """Round up to nearest standard package size. Always rounds up.

    A missing/non-positive package size means "no rounding unit", so the raw
    max stock is returned unchanged.
    """
    try:
        pkg = float(package_size)
    except (TypeError, ValueError):
        return max_stock
    if pkg <= 0:
        return max_stock
    return ceil(max_stock / pkg) * pkg


def calculate_storage_standards(
    forecast: List[float],
    demand_history: List[float],
    lead_time_days: int,
    coverage_period_days: int,
    service_level: float,
    package_size: float,
    safety_stock_method: str = 'auto',
    config: Dict = None
) -> Dict:
    """
    Calculate all storage standards for a SKU.
    
    Returns:
        Dict with all calculated values
    """
    from .safety_stock import calculate_safety_stock
    
    # Calculate safety stock
    ss_result = calculate_safety_stock(
        demand_history,
        lead_time_days,
        service_level / 100,  # Convert from percentage
        safety_stock_method,
        config
    )
    safety_stock = ss_result['safety_stock']
    
    # Calculate ROP
    rop = calculate_reorder_point(forecast, lead_time_days, safety_stock)
    
    # Calculate Max Stock
    max_stock = calculate_max_stock(forecast, safety_stock, coverage_period_days)
    
    # Round to package
    max_stock_rounded = round_to_package(max_stock, package_size)
    
    return {
        'safety_stock': safety_stock,
        'reorder_point': rop,
        'max_stock': max_stock,
        'max_stock_rounded': max_stock_rounded,
        'safety_stock_method': ss_result['method'],
        'cv': ss_result['cv'],
        'adi': ss_result['adi'],
    }
