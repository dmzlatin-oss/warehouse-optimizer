from django.contrib import admin
from .models import StorageStandardParams, ForecastResult, StorageStandard

@admin.register(StorageStandardParams)
class StorageStandardParamsAdmin(admin.ModelAdmin):
    list_display = ['sku', 'warehouse', 'service_level', 'lead_time_days', 'coverage_period_days']
    list_filter = ['warehouse']

@admin.register(ForecastResult)
class ForecastResultAdmin(admin.ModelAdmin):
    list_display = ['sku', 'warehouse', 'model_name', 'wape', 'forecast_month1']
    list_filter = ['warehouse', 'model_name']

@admin.register(StorageStandard)
class StorageStandardAdmin(admin.ModelAdmin):
    list_display = ['sku', 'warehouse', 'safety_stock', 'reorder_point', 'max_stock_rounded']
    list_filter = ['warehouse', 'safety_stock_method']
