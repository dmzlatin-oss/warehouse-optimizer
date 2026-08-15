class WarehouseContextMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        warehouse_id = request.session.get('warehouse_id')
        if warehouse_id:
            from apps.warehouses.models import Warehouse
            try:
                request.warehouse = Warehouse.objects.get(id=warehouse_id)
            except Warehouse.DoesNotExist:
                request.warehouse = None
        else:
            request.warehouse = None

        response = self.get_response(request)
        return response
