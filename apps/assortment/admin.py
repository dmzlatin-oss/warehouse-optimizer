from django.contrib import admin
from .models import AssortmentTask
from apps.storage_standards.models import AssortmentStandard

class AssortmentStandardInline(admin.TabularInline):
    model = AssortmentStandard
    extra = 0

@admin.register(AssortmentTask)
class AssortmentTaskAdmin(admin.ModelAdmin):
    list_display = ['warehouse', 'status', 'target_coverage', 'optimization_criterion', 'created_at']
    list_filter = ['status', 'warehouse']
    inlines = [AssortmentStandardInline]
