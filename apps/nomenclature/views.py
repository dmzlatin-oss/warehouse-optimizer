from django.shortcuts import render, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from .models import SKU, BusinessLine, ProductGroup
from apps.core import access


ALLOWED_SORT_FIELDS = {
    'exchange_code', 'article', 'name', 'business_line__name', 'product_group__name',
    'collection', 'series', 'size', 'colour', 'surface_type', 'price_segment',
    'package_type', 'standard_package_size', 'box_package_size', 'unit_of_measure',
    'shipping_place', 'collection_year', 'is_active', 'allowed_shipment_in_boxes',
    'flagship_collection', 'discontinued',
}

TEXT_FILTERS = {
    'search': 'name', 'article': 'article', 'collection': 'collection',
    'series': 'series', 'size': 'size', 'shipping_place': 'shipping_place',
    'colour': 'colour',
}

SELECT_FILTERS = {
    'business_line': 'business_line__name', 'product_group': 'product_group__name',
    'surface_type': 'surface_type', 'package_type': 'package_type',
    'price_segment': 'price_segment',
}


def _apply_filters(queryset, params):
    for param, field in TEXT_FILTERS.items():
        val = params.get(param, '').strip()
        if val:
            queryset = queryset.filter(**{f'{field}__icontains': val})
    for param, field in SELECT_FILTERS.items():
        val = params.get(param, '')
        if val:
            queryset = queryset.filter(**{field: val})

    # Boolean filters
    for param, field in [
        ('is_active', 'is_active'), ('discontinued', 'discontinued'),
        ('flagship', 'flagship_collection'), ('boxes', 'allowed_shipment_in_boxes'),
    ]:
        val = params.get(param, '')
        if val == '1':
            queryset = queryset.filter(**{field: True})
        elif val == '0':
            queryset = queryset.filter(**{field: False})

    return queryset


@login_required
@access.division_required
def sku_list(request):
    filter_opts = {
        'business_lines': list(BusinessLine.objects.values_list('name', flat=True).order_by('name')),
        'product_groups': list(ProductGroup.objects.values_list('name', flat=True).order_by('name')),
        'surfaces': list(SKU.objects.exclude(surface_type='').values_list('surface_type', flat=True).distinct().order_by('surface_type')),
        'colours': list(SKU.objects.exclude(colour='').values_list('colour', flat=True).distinct().order_by('colour')),
        'packages': list(SKU.objects.exclude(package_type='').values_list('package_type', flat=True).distinct().order_by('package_type')),
        'segments': list(SKU.objects.exclude(price_segment='').values_list('price_segment', flat=True).distinct().order_by('price_segment')),
    }
    return render(request, 'nomenclature/sku_list.html', {'filter_opts': filter_opts})


@login_required
@access.division_required
def sku_api(request):
    page = int(request.GET.get('page', 1))
    page_size = int(request.GET.get('page_size', 100))
    sort = request.GET.get('sort', 'exchange_code')
    order = request.GET.get('order', 'asc')
    offset = (page - 1) * page_size

    queryset = SKU.objects.select_related('business_line', 'product_group')
    queryset = _apply_filters(queryset, request.GET)

    # Sort
    if sort in ALLOWED_SORT_FIELDS:
        prefix = '' if order == 'asc' else '-'
        queryset = queryset.order_by(f'{prefix}{sort}')

    total = queryset.count()
    page_ids = list(queryset.values_list('id', flat=True)[offset:offset + page_size])

    if not page_ids:
        return JsonResponse({'total': total, 'page': page, 'page_size': page_size, 'pages': 0, 'rows': []})

    skus = list(SKU.objects.filter(id__in=page_ids).select_related('business_line', 'product_group'))
    sku_map = {s.id: s for s in skus}
    ordered = [sku_map[sid] for sid in page_ids if sid in sku_map]

    data = []
    for s in ordered:
        data.append({
            'id': s.id,
            'code': s.exchange_code,
            'article': s.article,
            'name': s.name,
            'bl': str(s.business_line) if s.business_line else '',
            'pg': str(s.product_group) if s.product_group else '',
            'col': s.collection,
            'ser': s.series,
            'sz': s.size,
            'clr': s.colour,
            'surf': s.surface_type,
            'seg': s.price_segment,
            'pkg': s.package_type,
            'sps': str(s.standard_package_size) if s.standard_package_size else '',
            'bps': str(s.box_package_size) if s.box_package_size else '',
            'uom': s.unit_of_measure,
            'ship': s.shipping_place,
            'yr': s.collection_year or '',
            'act': s.is_active,
            'box': s.allowed_shipment_in_boxes,
            'flg': s.flagship_collection,
            'disc': s.discontinued,
        })

    return JsonResponse({
        'total': total, 'page': page, 'page_size': page_size,
        'pages': (total + page_size - 1) // page_size, 'rows': data,
    })


@login_required
def sku_detail(request, pk):
    sku = get_object_or_404(SKU, pk=pk)
    return render(request, 'nomenclature/sku_detail.html', {'sku': sku})
