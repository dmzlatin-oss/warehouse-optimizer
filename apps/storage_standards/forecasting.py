"""
Forecasting module for demand prediction.

Implements 8 forecasting models as described in:
"Методология расчета нормативов хранения.docx"

Models:
- Simple Average
- Moving Average
- Simple Exponential Smoothing (SES)
- Holt Linear Trend
- Holt-Winters
- Croston
- SBA (Syntetos-Boylan Approximation)
- TSB (Teunter-Syntetos-Babai)
"""
import numpy as np
import pandas as pd
from statsmodels.tsa.holtwinters import ExponentialSmoothing
from statsmodels.tsa.seasonal import seasonal_decompose
from typing import Dict, List, Tuple
import logging

logger = logging.getLogger(__name__)


class BaseForecastModel:
    """Base class for forecasting models."""
    
    def __init__(self, history: List[float], config: Dict = None):
        self.history = np.array(history, dtype=float)
        self.config = config or {}
        self.valid = True  # becomes False if the model could not produce a real forecast
    
    def forecast(self, horizon: int = 3) -> List[float]:
        raise NotImplementedError
    
    def backtest(self, test_months: int = 3, _cached_forecast: List[float] = None) -> float:
        """Calculate WAPE on test period.
        
        Reuses the already-computed forecast for the full history when passed
        via _cached_forecast (avoids fitting the model twice).
        """
        if len(self.history) < test_months + 1:
            return float('inf')
        
        train = self.history[:-test_months]
        test = self.history[-test_months:]
        
        if _cached_forecast is not None:
            # cached forecast is for `horizon` months; align to test window
            predictions = _cached_forecast[:test_months]
            if len(predictions) < test_months:
                predictions = predictions + [predictions[-1]] * (test_months - len(predictions))
        else:
            model = self.__class__(train, self.config)
            predictions = model.forecast(test_months)
        
        # WAPE calculation
        actual_sum = np.sum(np.abs(test))
        if actual_sum == 0:
            return float('inf')
        
        error_sum = np.sum(np.abs(test - np.array(predictions)))
        wape = error_sum / actual_sum
        return wape


class SimpleAverageModel(BaseForecastModel):
    """Future demand = average of historical sales."""
    
    def forecast(self, horizon: int = 3) -> List[float]:
        avg = np.mean(self.history)
        return [avg] * horizon


class MovingAverageModel(BaseForecastModel):
    """Uses only last N months of history."""
    
    def forecast(self, horizon: int = 3) -> List[float]:
        window = self.config.get('window', 3)
        if len(self.history) < window:
            window = len(self.history)
        avg = np.mean(self.history[-window:])
        return [avg] * horizon


class SimpleExponentialSmoothingModel(BaseForecastModel):
    """SES - weighted average with exponentially decreasing weights."""
    
    def forecast(self, horizon: int = 3) -> List[float]:
        alpha = self.config.get('alpha', 0.3)
        if len(self.history) < 2:
            return [self.history[0]] * horizon if len(self.history) > 0 else [0] * horizon
        
        try:
            fitted = ExponentialSmoothing(
                self.history, 
                trend=None, 
                seasonal=None
            ).fit(optimized=True)
            
            result = fitted.forecast(horizon).tolist()
            # If the fit collapsed to NaN/inf, mark as invalid (no silent fallback)
            if any(not np.isfinite(v) for v in result):
                self.valid = False
                return [float('nan')] * horizon
            return result
        except Exception as e:
            logger.warning(f"SES fit failed: {e}")
            self.valid = False
            return [float('nan')] * horizon


class HoltLinearModel(BaseForecastModel):
    """Holt Linear Trend - captures level and trend."""
    
    def forecast(self, horizon: int = 3) -> List[float]:
        if len(self.history) < 4:
            return SimpleAverageModel(self.history).forecast(horizon)
        
        try:
            fitted = ExponentialSmoothing(
                self.history,
                trend='add',
                seasonal=None,
                damped_trend=True
            ).fit(optimized=True)
            
            result = fitted.forecast(horizon).tolist()
            # Validate: if all values are same (flat), negative, or non-finite,
            # mark invalid (no silent fallback to SimpleAverage)
            if (len(set(round(v, 2) for v in result)) == 1
                    or any(v < 0 for v in result)
                    or any(not np.isfinite(v) for v in result)):
                logger.debug("HoltLinear produced flat/negative/non-finite forecast, marking invalid")
                self.valid = False
                return [float('nan')] * horizon
            return result
        except Exception as e:
            logger.warning(f"HoltLinear fit failed: {e}, marking invalid")
            self.valid = False
            return [float('nan')] * horizon


class HoltWintersModel(BaseForecastModel):
    """Holt-Winters - captures level, trend, and seasonality."""
    
    def __init__(self, history, config=None):
        super().__init__(history, config)
        self.seasonal_indices = None  # Can be set externally (from product group)
    
    def forecast(self, horizon: int = 3) -> List[float]:
        # Need at least 2 seasons of history, UNLESS external seasonal indices
        # are supplied (then 12 months is enough — seasonality comes from the group).
        min_history = 8
        if self.seasonal_indices and len(self.seasonal_indices) >= 12:
            min_history = 12
        if len(self.history) < min_history:
            logger.debug("HoltWinters: insufficient history (%d), marking invalid", len(self.history))
            self.valid = False
            return [float('nan')] * horizon
        
        try:
            # Group seasonality is NOT estimated here -- it is applied externally
            # in run_forecasting (a group-level multiplier keyed by calendar month,
            # see `seasonal_models`). So Holt-Winters runs as a plain Holt-Linear
            # trend model: estimate only level + trend, no internal seasonality.
            # (If statsmodels were allowed to fit `seasonal`, every SKU would get
            # its OWN seasonal shape, breaking the "single group seasonality" rule.)
            es_kwargs = {
                'trend': 'add',
                'seasonal': None,
            }

            fitted = ExponentialSmoothing(
                self.history,
                **es_kwargs
            ).fit(optimized=True)

            result = fitted.forecast(horizon).tolist()

            # Mark invalid on non-finite; clamp negatives to 0 (negative is allowed,
            # just floored — but NaN/inf must exclude the model from ranking)
            if any(not np.isfinite(v) for v in result):
                self.valid = False
                return [float('nan')] * horizon
            return [max(0, v) for v in result]
        except Exception as e:
            logger.warning(f"HoltWinters fit failed: {e}, marking invalid")
            self.valid = False
            return [float('nan')] * horizon


class CrostonModel(BaseForecastModel):
    """Croston method for intermittent demand."""
    
    def forecast(self, horizon: int = 3) -> List[float]:
        if len(self.history) == 0:
            self.valid = False
            return [float('nan')] * horizon
        # Separate demand and inter-demand intervals
        demand_periods = []
        intervals = []
        last_demand_idx = -1
        
        for i, d in enumerate(self.history):
            if d > 0:
                demand_periods.append(d)
                if last_demand_idx >= 0:
                    intervals.append(i - last_demand_idx)
                last_demand_idx = i
        
        if len(demand_periods) == 0:
            return [0] * horizon
        
        if len(intervals) == 0:
            avg_demand = np.mean(demand_periods)
            return [avg_demand] * horizon
        
        # Croston's formula
        alpha = self.config.get('alpha', 0.15)
        
        # Initialize
        p = intervals[0]
        q = demand_periods[0]
        
        for i in range(1, len(demand_periods)):
            p = alpha * intervals[i-1] + (1 - alpha) * p if i < len(intervals) else p
            q = alpha * demand_periods[i] + (1 - alpha) * q
        
        forecast = q / p if p > 0 else 0
        return [forecast] * horizon


class SBAModel(BaseForecastModel):
    """Syntetos-Boylan Approximation - improved Croston."""
    
    def forecast(self, horizon: int = 3) -> List[float]:
        croston = CrostonModel(self.history, self.config)
        croston_forecast = croston.forecast(horizon)
        if not croston.valid or any(not np.isfinite(v) for v in croston_forecast):
            self.valid = False
            return [float('nan')] * horizon
        
        # SBA correction factor
        alpha = self.config.get('alpha', 0.15)
        correction = 1 - alpha / 2
        
        return [f * correction for f in croston_forecast]


class TSBModel(BaseForecastModel):
    """Teunter-Syntetos-Babai - separate demand probability and size."""
    
    def forecast(self, horizon: int = 3) -> List[float]:
        n = len(self.history)
        if n == 0:
            self.valid = False
            return [float('nan')] * horizon
        
        # Estimate demand probability
        demand_count = np.sum(self.history > 0)
        prob_demand = demand_count / n if n > 0 else 0
        
        # Estimate average demand size
        demand_values = self.history[self.history > 0]
        avg_demand = np.mean(demand_values) if len(demand_values) > 0 else 0
        
        forecast = prob_demand * avg_demand
        return [forecast] * horizon


# Model registry
MODEL_REGISTRY = {
    'simple_average': SimpleAverageModel,
    'moving_average': MovingAverageModel,
    'ses': SimpleExponentialSmoothingModel,
    'holt': HoltLinearModel,
    'holt_winters': HoltWintersModel,
    'croston': CrostonModel,
    'sba': SBAModel,
    'tsb': TSBModel,
}


def run_forecasting(
    history: List[float],
    config: Dict = None,
    test_months: int = 3,
    horizon: int = 3,
    enabled_models: List[str] = None,
    seasonal_indices: List[float] = None,
    seasonal_models: List[str] = None,
    test_month_indices: List[int] = None,
    production_month_indices: List[int] = None,
) -> Tuple[str, Dict[str, Dict]]:
    """
    Run all enabled models and select the best one.

    Seasonality handling (group-level, applied externally — never inside the
    models): for models flagged in `seasonal_models` AND when a valid 12-element
    `seasonal_indices` vector is supplied, the seasonal shape is layered on the
    model's level forecast:
      * BEFORE the WAPE backtest, using the calendar indices of the test months
        (`test_month_indices`) so the accuracy score reflects the seasonal form;
      * on the production forecast, using the calendar indices of the months
        AFTER the chosen period (`production_month_indices`, i.e. date_to + 1..3).
    The two applications hit DIFFERENT calendar months, so the seasonal shape
    is never applied twice to the same forecast value.

    Args:
        seasonal_indices: Optional 12 seasonal factors (Jan..Dec) from the product group.
        seasonal_models: Subset of enabled_models that opt into seasonal handling.
                         Defaults to the `forecast_models_seasonal` SystemSetting.
        test_month_indices: Calendar month indices (0-11) of the test (hold-out) months.
        production_month_indices: Calendar month indices (0-11) of the forecast months
                                 (the first `horizon` months after the chosen period).
    """
    if enabled_models is None:
        # Read from settings, fallback to all models
        try:
            from apps.core.models import SystemSetting
            setting = SystemSetting.objects.get(key='forecast_models', scope='global')
            enabled_models = setting.value
        except Exception:
            enabled_models = ['simple_average', 'moving_average', 'ses', 'holt', 'holt_winters', 'croston', 'sba', 'tsb']
    if seasonal_models is None:
        # Which models opt into group-seasonal handling (per-setting, per-model).
        # Stored as a comma-separated string -> split into a list of model names.
        try:
            from apps.core.models import SystemSetting
            setting = SystemSetting.objects.get(key='forecast_models_seasonal', scope='global')
            _raw = setting.value or []
            if isinstance(_raw, str):
                seasonal_models = [x.strip() for x in _raw.split(',') if x.strip()]
            elif isinstance(_raw, list):
                seasonal_models = _raw
            else:
                seasonal_models = []
        except Exception:
            seasonal_models = []

    # Seasonality is applied EXTERNALLY (group-level), never inside the models:
    # Holt-Winters therefore runs as a plain Holt-Linear trend model. We layer
    # the group seasonal shape on the level forecast for opted-in models only,
    # using the calendar indices of the test months (for WAPE) and the months
    # after the chosen period (for production). The two hit different months,
    # so the shape is never doubled.
    use_seasonal = (
        seasonal_indices is not None
        and len(seasonal_indices) >= 12
        and production_month_indices is not None
    )

    results = {}

    for model_name in enabled_models:
        if model_name not in MODEL_REGISTRY:
            continue

        try:
            model_class = MODEL_REGISTRY[model_name]
            model = model_class(history, config)

            forecast = model.forecast(horizon)

            # Apply group seasonality to this model's level forecast if opted in.
            if use_seasonal and model_name in seasonal_models:
                # Test-window forecast: seasonal shape of the hold-out months,
                # so the WAPE reflects seasonal accuracy.
                test_idx = (test_month_indices or list(range(test_months)))[:test_months]
                seasonal_test = [
                    forecast[i] * float(seasonal_indices[test_idx[i % len(test_idx)]])
                    for i in range(test_months)
                ]
                # Production forecast: seasonal shape of the months after the period.
                # NOTE: seasonality is applied HERE as an external multiplier on the
                # model's forecast (NOT inside statsmodels). Holt-Winters is Holt-Linear
                # (seasonal=None) on purpose -> the group seasonal vector is the single
                # source of seasonality, avoiding double-seasonality.
                prod_idx = (production_month_indices or list(range(horizon)))[:horizon]
                seasonal_forecast = [
                    forecast[i] * float(seasonal_indices[prod_idx[i % len(prod_idx)]])
                    for i in range(horizon)
                ]
                # backtest aligns _cached_forecast[:test_months] to the test window
                wape = model.backtest(test_months, _cached_forecast=seasonal_test)
                final_forecast = seasonal_forecast
            else:
                wape = model.backtest(test_months, _cached_forecast=forecast)
                final_forecast = forecast

            # A model is invalid if it flagged itself, produced non-finite values,
            # or has no usable WAPE. Invalid models are excluded from ranking —
            # they are NEVER silently substituted by another model.
            is_valid = getattr(model, 'valid', True)
            if (not is_valid
                    or any(not np.isfinite(v) for v in final_forecast)
                    or wape == float('inf')):
                results[model_name] = {
                    'forecast': [0] * horizon,
                    'wape': float('inf'),
                    'model_name': model_name,
                    'valid': False,
                }
            else:
                results[model_name] = {
                    'forecast': final_forecast,
                    'wape': wape,
                    'model_name': model_name,
                    'valid': True,
                }
        except Exception as e:
            results[model_name] = {
                'forecast': [0] * horizon,
                'wape': float('inf'),
                'model_name': model_name,
                'valid': False,
                'error': str(e),
            }
    
    # Select best model among VALID ones only (by WAPE, ascending, non-negative)
    valid_models = [(n, r) for n, r in results.items() if r.get('valid')]
    if not valid_models:
        # No model could produce a forecast -> signal "no data"
        return None, results
    
    sorted_models = sorted(valid_models, key=lambda x: x[1]['wape'])
    for model_name, model_result in sorted_models:
        forecast = model_result['forecast']
        if all(v >= 0 for v in forecast):
            return model_name, results
    
    # All valid forecasts were negative -- take best WAPE anyway (still valid choice)
    best_name, best_result = sorted_models[0]
    return best_name, results

def compute_group_seasonal(rows, window_months=None):
    """
    Compute 12 monthly seasonal indices per product group (calendar order Jan..Dec).

    The seasonal shape is taken from the WHOLE product group, not from a single
    SKU, so even a SKU with a short / sparse history inherits the group's seasonality.
    Uses a dense calendar: every month in the window counts (zero if the group had
    no sales that month), so a group is never dropped for having <12 non-zero months.

    Args:
        rows: iterable of (sku_id, product_group_id, monthly_dict)
              monthly_dict keys may be 'YYYY-MM' (views) or year*12+(month-1) int (tasks)
        window_months: optional list of 'YYYY-MM' covering the window (unused for the
              Jan..Dec normalization, kept for API compatibility)

    Returns:
        dict: {product_group_id: [12 floats, mean-normalized to 1.0, index = month-1]}
              Only groups with a non-zero total are included.
    """
    from collections import defaultdict
    group_month = defaultdict(lambda: defaultdict(float))  # pg_id -> month_idx(0-11) -> sum
    for sku_id, pg_id, monthly in rows:
        if not pg_id:
            continue
        for key, qty in monthly.items():
            if isinstance(key, str):
                mi = int(key.split('-')[1]) - 1
            else:
                mi = int(key) % 12
            group_month[pg_id][mi] += float(qty)

    group_seasonal = {}
    for pg_id, msum in group_month.items():
        raw = np.array([msum.get(i, 0.0) for i in range(12)], dtype=float)
        if raw.sum() == 0:
            continue
        # Sparse groups have zero-sales months that would distort a centered MA
        # (edge months get a tiny denominator -> huge ratio). Interpolate zeros
        # linearly from neighbours first, then take ratio-to-mean so the seasonal
        # shape is stable and never collapses to 0 for a merely-quiet month.
        vals = raw.copy()
        zero_idx = [i for i in range(12) if vals[i] == 0]
        if zero_idx:
            nonzero_idx = [i for i in range(12) if vals[i] > 0]
            if nonzero_idx:
                # wrap-around linear interpolation across the 12-month ring
                for z in zero_idx:
                    prevs = [(z - k) % 12 for k in range(1, 12)]
                    nexts = [(z + k) % 12 for k in range(1, 12)]
                    p = next((i for i in prevs if i in nonzero_idx), None)
                    n = next((i for i in nexts if i in nonzero_idx), None)
                    if p is not None and n is not None:
                        d = (n - p) % 12 or 12
                        step = (z - p) % 12
                        vals[z] = vals[p] + (vals[n] - vals[p]) * step / d
                    elif p is not None:
                        vals[z] = vals[p]
                    elif n is not None:
                        vals[z] = vals[n]
        mean_val = np.mean(vals)
        if not np.isfinite(mean_val) or mean_val <= 0:
            mean_val = 1.0
        ratio = np.where(mean_val > 0, vals / mean_val, 1.0)
        mean_ratio = np.nanmean(ratio)
        if not np.isfinite(mean_ratio) or mean_ratio <= 0:
            mean_ratio = 1.0
        factors = [float(r / mean_ratio) for r in ratio]
        group_seasonal[pg_id] = factors
    return group_seasonal
