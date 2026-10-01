from celery import shared_task
from django.utils import timezone
import numpy as np
from decimal import Decimal
import logging

logger = logging.getLogger(__name__)


@shared_task(bind=True, max_retries=0)
def calculate_task_standards(self, task_id: int):
    """Compute storage standards for one assortment task, in the background.

    This is the background entry point for the SAME pipeline the
    ``standards_calculate`` view uses (``_calculate_all_standards``) — it is NOT
    the legacy warehouse-wide task below. Keeping one pipeline means the numbers
    are identical whether a user waits on an HTTP response or polls a task.

    Concurrency: re-uses the same compare-and-swap claim as the view, so a
    request and a queued job can never both calculate the same task. A task that
    is already ``running`` is skipped rather than recalculated.
    """
    from django.utils import timezone as _tz
    from apps.assortment.models import AssortmentTask
    from .models import AssortmentStandard
    from .views import _calculate_all_standards

    claimed = AssortmentTask.objects.filter(
        pk=task_id, status__in=['pending', 'failed', 'completed']
    ).update(status='running', started_at=_tz.now())
    if not claimed:
        logger.info('calculate_task_standards: task %s already running, skipped', task_id)
        return {'ok': False, 'skipped': True, 'task_id': task_id}

    try:
        task = AssortmentTask.objects.get(pk=task_id)
        _calculate_all_standards(task, recalculate=True)
        count = AssortmentStandard.objects.filter(task=task).count()
    except Exception as exc:
        AssortmentTask.objects.filter(pk=task_id).update(status='failed')
        logger.exception('calculate_task_standards failed for task %s: %s', task_id, exc)
        raise

    AssortmentTask.objects.filter(pk=task_id).update(status='completed')
    logger.info('calculate_task_standards: task %s done, %s standards', task_id, count)
    return {'ok': True, 'count': count, 'task_id': task_id}


@shared_task(bind=True)
def run_storage_standards_task(
    self,
    warehouse_id: int,
    service_level: float = 95,
    lead_time_days: int = 21,
    coverage_period_days: int = 45,
):
    """
    Run storage standards calculation for all active SKUs in a warehouse.
    """
    from .models import StorageStandard, StorageStandardParams, ForecastResult
    from .forecasting import run_forecasting
    from .calculator import calculate_storage_standards
    from apps.warehouses.models import Warehouse
    from apps.nomenclature.models import SKU
    from apps.sales.models import SalesHistory
    from apps.stock.models import StockLevel
    from apps.core.models import CalculationRun
    
    warehouse = Warehouse.objects.get(id=warehouse_id)
    
    # Create calculation run
    calc_run = CalculationRun.objects.create(
        run_type='storage_standards',
        warehouse=warehouse,
        status='running',
        params={
            'service_level': service_level,
            'lead_time_days': lead_time_days,
            'coverage_period_days': coverage_period_days,
        },
    )
    
    try:
        # Get all active SKUs
        skus = SKU.objects.filter(
            is_active=True,
            discontinued=False,
        )
        
        # Get sales history by SKU (keep dates for monthly aggregation + seasonality)
        sales_by_sku = {}
        for sale in SalesHistory.objects.filter(
            warehouse=warehouse,
            sku__in=skus,
        ).select_related('sku').order_by('date'):
            sku_id = sale.sku_id
            if sku_id not in sales_by_sku:
                sales_by_sku[sku_id] = []
            sales_by_sku[sku_id].append((sale.date, float(sale.quantity)))
        
        # Build per-product-group seasonal indices (shared with the UI path so the
        # chosen model is identical regardless of where forecasting is launched).
        from .forecasting import compute_group_seasonal
        seasonal_rows = []
        for sku in skus:
            hist = sales_by_sku.get(sku.id, [])
            if not hist:
                continue
            monthly = {}
            for d, q in hist:
                key = d.year * 12 + (d.month - 1)
                monthly[key] = monthly.get(key, 0.0) + q
            seasonal_rows.append((sku.id, sku.product_group_id, monthly))
        group_seasonal = compute_group_seasonal(seasonal_rows)

        
        # Process each SKU
        processed = 0
        for sku in skus:
            try:
                # Get demand history
                demand_history = [q for _, q in sales_by_sku.get(sku.id, [])]
                
                if len(demand_history) < 3:
                    # Not enough data, create starter standard
                    StorageStandard.objects.update_or_create(
                        warehouse=warehouse,
                        sku=sku,
                        defaults={
                            'forecast_model': 'starter',
                            'safety_stock_method': 'starter',
                            'safety_stock': 0,
                            'reorder_point': 0,
                            'max_stock': 0,
                            'max_stock_rounded': 0,
                            'is_new_product': True,
                            'starter_standard': sku.standard_package_size or 10,
                            'calculation_run': calc_run,
                        }
                    )
                    continue
                
                # Aggregate by calendar month for forecasting (continuous series,
                # zero-filled, so intermittent-demand and seasonal models see a
                # gap-free monthly timeline — same logic as the UI path).
                monthly_sales = aggregate_monthly(sales_by_sku.get(sku.id, []))
                
                # Run forecasting
                seasonal = group_seasonal.get(sku.product_group_id, None)
                best_model, forecast_results = run_forecasting(
                    monthly_sales,
                    test_months=min(3, len(monthly_sales) // 4),
                    horizon=3,
                    seasonal_indices=seasonal,
                )
                
                # No model could produce a valid forecast -> "no data"
                if best_model is None:
                    StorageStandard.objects.update_or_create(
                        warehouse=warehouse,
                        sku=sku,
                        defaults={
                            'forecast_model': 'нет данных',
                            'safety_stock_method': 'none',
                            'safety_stock': 0,
                            'reorder_point': 0,
                            'max_stock': 0,
                            'max_stock_rounded': 0,
                            'is_new_product': False,
                            'starter_standard': None,
                            'calculation_run': calc_run,
                        }
                    )
                    ForecastResult.objects.update_or_create(
                        warehouse=warehouse,
                        sku=sku,
                        defaults={
                            'model_name': 'нет данных',
                            'wape': Decimal('0'),
                            'forecast_month1': 0,
                            'forecast_month2': 0,
                            'forecast_month3': 0,
                            'calculation_run': calc_run,
                        }
                    )
                    processed += 1
                    continue
                
                forecast_values = forecast_results[best_model]['forecast']
                wape = forecast_results[best_model]['wape']
                
                # Save forecast result
                ForecastResult.objects.update_or_create(
                    warehouse=warehouse,
                    sku=sku,
                    defaults={
                        'model_name': best_model,
                        'wape': Decimal(str(wape)),
                        'forecast_month1': Decimal(str(forecast_values[0])),
                        'forecast_month2': Decimal(str(forecast_values[1])) if len(forecast_values) > 1 else 0,
                        'forecast_month3': Decimal(str(forecast_values[2])) if len(forecast_values) > 2 else 0,
                        'calculation_run': calc_run,
                    }
                )
                
                # Calculate storage standards
                package_size = float(sku.standard_package_size or 1)
                
                standards = calculate_storage_standards(
                    forecast=forecast_values,
                    demand_history=demand_history,
                    lead_time_days=lead_time_days,
                    coverage_period_days=coverage_period_days,
                    service_level=service_level,
                    package_size=package_size,
                )
                
                # Save storage standard
                StorageStandard.objects.update_or_create(
                    warehouse=warehouse,
                    sku=sku,
                    defaults={
                        'forecast_model': best_model,
                        'safety_stock_method': standards['safety_stock_method'],
                        'safety_stock': Decimal(str(standards['safety_stock'])),
                        'reorder_point': Decimal(str(standards['reorder_point'])),
                        'max_stock': Decimal(str(standards['max_stock'])),
                        'max_stock_rounded': Decimal(str(standards['max_stock_rounded'])),
                        'is_new_product': False,
                        'starter_standard': None,
                        'transition_date': None,
                        'calculation_run': calc_run,
                    }
                )
                
                processed += 1
                
            except Exception as e:
                logger.warning(f"Failed to process SKU {sku.id}: {e}")
                continue
        
        # Update calculation run
        calc_run.status = 'completed'
        calc_run.completed_at = timezone.now()
        calc_run.summary = {
            'processed_skus': processed,
            'total_skus': skus.count(),
        }
        calc_run.save()
        
        logger.info(f"Storage standards calculation completed: {processed}/{skus.count()} SKUs")
        
    except Exception as e:
        calc_run.status = 'failed'
        calc_run.error_message = str(e)
        calc_run.save()
        logger.error(f"Storage standards calculation failed: {e}")
        raise


def aggregate_monthly(dated_sales: list) -> list:
    """
    Aggregate dated sales to a continuous CALENDAR-MONTHLY series.

    Args:
        dated_sales: list of (date, qty) tuples (date may be datetime.date or a
                     'YYYY-MM-DD' string).

    Returns:
        list of monthly totals, one per month from the first to the last month
        present, with zero-filled gaps so the series is gap-free (required for
        intermittent-demand and seasonal models). Order is chronological.
    """
    if not dated_sales:
        return []

    def _month_key(d):
        if hasattr(d, 'year'):
            return (d.year, d.month)
        s = str(d)
        return (int(s[:4]), int(s[5:7]))

    totals = {}
    for d, q in dated_sales:
        totals[_month_key(d)] = totals.get(_month_key(d), 0.0) + float(q)

    if not totals:
        return []

    keys = sorted(totals.keys())
    start_y, start_m = keys[0]
    end_y, end_m = keys[-1]

    series = []
    y, m = start_y, start_m
    while (y, m) <= (end_y, end_m):
        series.append(totals.get((y, m), 0.0))
        m += 1
        if m > 12:
            m = 1
            y += 1
    return series
