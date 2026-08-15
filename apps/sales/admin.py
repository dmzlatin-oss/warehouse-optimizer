from django.contrib import admin
from .models import SalesHistory

@admin.register(SalesHistory)
class SalesHistoryAdmin(admin.ModelAdmin):
    list_display = ['order_number', 'warehouse', 'sku', 'date', 'quantity', 'revenue']
    list_filter = ['warehouse', 'date']
    date_hierarchy = 'date'
