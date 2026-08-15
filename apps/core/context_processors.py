def warehouse_context(request):
    context = {
        'current_warehouse': getattr(request, 'warehouse', None),
    }
    return context
