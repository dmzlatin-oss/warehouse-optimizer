from django.contrib import admin
from .models import SKU, BusinessLine, ProductGroup

@admin.register(SKU)
class SKUAdmin(admin.ModelAdmin):
    list_display = ['exchange_code', 'article', 'name', 'business_line', 'product_group', 'is_active']
    list_filter = ['business_line', 'product_group', 'is_active', 'is_new']
    search_fields = ['exchange_code', 'article', 'name']

@admin.register(BusinessLine)
class BusinessLineAdmin(admin.ModelAdmin):
    list_display = ['name']

@admin.register(ProductGroup)
class ProductGroupAdmin(admin.ModelAdmin):
    list_display = ['name', 'business_line']
