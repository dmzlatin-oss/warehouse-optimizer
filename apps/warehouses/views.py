from django.shortcuts import render, get_object_or_404, redirect
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.db.models import Q
from .models import Warehouse
from apps.core import access


def _apply_filters(queryset, params):
    for param, field in [('search', 'id'), ('name', 'name'), ('code', 'code'), ('division', 'division')]:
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

    allowed_sort = {'id', 'name', 'code', 'division'}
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
        'division': w.division, 'active': w.is_active,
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
def warehouse_create(request):
    if request.method == 'POST':
        Warehouse.objects.create(
            name=request.POST.get('name'),
            code=request.POST.get('code'),
            division=request.POST.get('division'),
        )
        return redirect('warehouses:warehouse_list')
    return render(request, 'warehouses/warehouse_form.html')
