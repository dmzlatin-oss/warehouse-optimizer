from django.contrib import admin
from .models import StockLevel

@admin.register(StockLevel)
class StockLevelAdmin(admin.ModelAdmin):
    list_display = ['sku', 'warehouse', 'date', 'stock_quantity']
    list_filter = ['warehouse', 'date']
    date_hierarchy = 'date'
