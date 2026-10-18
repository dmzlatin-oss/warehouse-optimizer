"""Project middleware.

WarehouseContextMiddleware:
    Puts the session's warehouse on the request so every view sees the same
    division the reader is working in.

NoCacheHtmlMiddleware:
    The dashboard's own HTML/JS carries its own live theme and code, so serving
    a stale copy from the browser cache silently hides every fix the reader is
    waiting to see. Without these headers, even Ctrl+F5 can still hit the
    cached page on Chromium builds that send only a revalidation hint.
"""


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


class NoCacheHtmlMiddleware:
    """Set no-cache headers for HTML pages and static JS."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        path = request.path.lower()
        if path.endswith('.html') or path.endswith('.js') or path == '/' or path.endswith('/dashboard/') or path.endswith('/analytics/'):
            response['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
            response['Pragma'] = 'no-cache'
            response['Expires'] = '0'
        return response
