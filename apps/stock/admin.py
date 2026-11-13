from django.contrib import admin
from .models import StockLevel

@admin.register(StockLevel)
class StockLevelAdmin(admin.ModelAdmin):
    list_display = ['sku', 'division', 'date', 'stock_quantity', 'is_filled']
    list_filter = ['division', 'is_filled']
    date_hierarchy = 'date'
