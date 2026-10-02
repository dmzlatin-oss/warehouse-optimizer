from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.db.models import Count, Avg, Sum
from django.db.models.functions import TruncMonth
from apps.core import access


@login_required
def dashboard(request):
    return render(request, 'analytics/dashboard.html')


@login_required
@access.division_required
def kpi_api(request):
    """API endpoint for dashboard KPIs."""
    from apps.nomenclature.models import SKU
    from apps.storage_standards.models import StorageStandard
    from apps.storage_standards.models import AssortmentStandard
    from apps.sales.models import SalesHistory
    from apps.warehouses.models import Warehouse

    total_skus = SKU.objects.filter(is_active=True).count()
    total_sales_records = SalesHistory.objects.count()
    total_revenue = SalesHistory.objects.aggregate(t=Sum('revenue'))['t'] or 0
    avg_safety_stock = StorageStandard.objects.aggregate(avg=Avg('safety_stock'))['avg'] or 0

    # Assortment count (matrix flag lives on AssortmentResultItem = SSOT)
    latest_task = AssortmentStandard.objects.filter(
        result_item__selected=True
    ).values('task').order_by('-task__created_at').first()
    assortment_count = 0
    if latest_task:
        assortment_count = AssortmentStandard.objects.filter(
            task_id=latest_task['task'], result_item__selected=True
        ).count()

    # Sales by month (last 12 months)
    monthly_sales = list(
        SalesHistory.objects
        .annotate(month=TruncMonth('date'))
        .values('month')
        .annotate(count=Count('id'), total=Sum('revenue'))
        .order_by('month')
    )
    for m in monthly_sales:
        m['month'] = m['month'].isoformat() if m['month'] else None
        m['total'] = float(m['total'] or 0)

    # Sales by warehouse (top 10)
    sales_by_warehouse = list(
        SalesHistory.objects
        .values('warehouse__name')
        .annotate(count=Count('id'))
        .order_by('-count')[:10]
    )

    # Sales by business line
    sales_by_bl = list(
        SalesHistory.objects
        .filter(sku__business_line__isnull=False)
        .values('sku__business_line__name')
        .annotate(total=Sum('revenue'))
        .order_by('-total')[:5]
    )
    for b in sales_by_bl:
        b['total'] = float(b['total'] or 0)

    # Top 10 SKUs by revenue
    top_skus = list(
        SalesHistory.objects
        .values('sku__exchange_code', 'sku__name')
        .annotate(total=Sum('revenue'))
        .order_by('-total')[:10]
    )
    for s in top_skus:
        s['total'] = float(s['total'] or 0)

    # Standards by method
    standards_by_method = list(
        StorageStandard.objects
        .values('safety_stock_method')
        .annotate(count=Count('id'))
    )

    return JsonResponse({
        'total_skus': total_skus,
        'total_sales_records': total_sales_records,
        'total_revenue': float(total_revenue),
        'avg_safety_stock': float(avg_safety_stock),
        'assortment_count': assortment_count,
        'monthly_sales': monthly_sales,
        'sales_by_warehouse': sales_by_warehouse,
        'sales_by_business_line': sales_by_bl,
        'top_skus': top_skus,
        'standards_by_method': standards_by_method,
    })
