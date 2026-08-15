from django.contrib import admin
from .models import ExportTask

@admin.register(ExportTask)
class ExportTaskAdmin(admin.ModelAdmin):
    list_display = ['export_type', 'format', 'status', 'created_at']
    list_filter = ['status', 'format']
