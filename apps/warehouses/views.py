from django.shortcuts import render, get_object_or_404, redirect
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.db.models import Q
from .models import Warehouse, Division
from apps.core import access


def _apply_filters(queryset, params):
    for param, field in [('search', 'id'), ('name', 'name'), ('code', 'code'), ('division', 'division'), ('head_division', 'head_division')]:
        val = params.get(param, '').strip()
        if val:
            queryset = queryset.filter(**{f'{field}__icontains': val})
    return queryset


@login_required
def warehouse_list(request):
    divisions = list(Warehouse.objects.values_list('division', flat=True).distinct().order_by('division'))
    return render(request, 'warehouses/warehouse_list.html', {'divisions': divisions})


@login_required
@access.division_required
def warehouse_api(request):
    page = int(request.GET.get('page', 1))
    page_size = int(request.GET.get('page_size', 100))
    sort = request.GET.get('sort', 'id')
    order = request.GET.get('order', 'asc')
    offset = (page - 1) * page_size

    allowed_sort = {'id', 'name', 'code', 'division', 'head_division'}
    if sort not in allowed_sort:
        sort = 'id'

    queryset = Warehouse.objects.all()
    queryset = _apply_filters(queryset, request.GET)

    prefix = '' if order == 'asc' else '-'
    queryset = queryset.order_by(f'{prefix}{sort}')

    total = queryset.count()
    rows = queryset[offset:offset + page_size]

    data = [{
        'id': w.id, 'name': w.name, 'code': w.code,
        'division': w.division, 'head_division': (w.head_division or w.division),
        'active': w.is_active,
    } for w in rows]

    return JsonResponse({
        'total': total, 'page': page, 'page_size': page_size,
        'pages': (total + page_size - 1) // page_size, 'rows': data,
    })


@login_required
def warehouse_detail(request, pk):
    warehouse = get_object_or_404(Warehouse, pk=pk)
    return render(request, 'warehouses/warehouse_detail.html', {'warehouse': warehouse})


@login_required
def warehouse_update_head(request, pk):
    """Inline edit of 'Головное подразделение' for a warehouse."""
    if request.method != 'POST':
        return JsonResponse({'error': 'POST required'}, status=405)
    warehouse = get_object_or_404(Warehouse, pk=pk)
    # access check: admin or division access
    from apps.core import access
    if not access.is_admin(request.user) and not access.has_division_access(request.user, warehouse.division):
        return JsonResponse({'error': 'forbidden'}, status=403)
    val = (request.POST.get('head_division') or '').strip()
    if val:
        warehouse.head_division = val
        # keep ref in sync if a matching division exists
        div = Division.objects.filter(name=val).first()
        warehouse.head_division_ref = div
    else:
        warehouse.head_division = warehouse.division
        warehouse.head_division_ref = warehouse.division_ref
    warehouse.save(update_fields=['head_division', 'head_division_ref'])
    return JsonResponse({'ok': True, 'head_division': warehouse.head_division})


def warehouse_create(request):
    if request.method == 'POST':
        Warehouse.objects.create(
            name=request.POST.get('name'),
            code=request.POST.get('code'),
            division=request.POST.get('division'),
        )
        return redirect('warehouses:warehouse_list')
    return render(request, 'warehouses/warehouse_form.html')
