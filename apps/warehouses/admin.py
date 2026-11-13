from django.contrib import admin
from .models import Warehouse

@admin.register(Warehouse)
class WarehouseAdmin(admin.ModelAdmin):
    list_display = ['name', 'code', 'division', 'head_division', 'is_active']
    list_editable = ['head_division']
    list_filter = ['division', 'is_active']
    search_fields = ['name', 'code']
