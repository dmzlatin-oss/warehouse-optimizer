from django.shortcuts import render, get_object_or_404, redirect
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.http import FileResponse
from .models import ExportTask
from .tasks import generate_excel_export_task


@login_required
def export_list(request):
    exports = ExportTask.objects.all()[:50]
    return render(request, 'exports/export_list.html', {'exports': exports})


@login_required
def generate_export(request):
    if request.method == 'POST':
        export_type = request.POST.get('export_type')
        format_type = request.POST.get('format', 'xlsx')
        warehouse_id = request.POST.get('warehouse_id')
        
        task = ExportTask.objects.create(
            export_type=export_type,
            format=format_type,
            params={'warehouse_id': warehouse_id},
            triggered_by=request.user,
        )
        
        generate_excel_export_task.delay(task.id)
        
        messages.success(request, 'Экспорт запущен')
        return redirect('exports:export_list')
    
    from apps.warehouses.models import Warehouse
    warehouses = Warehouse.objects.filter(is_active=True)
    return render(request, 'exports/export_form.html', {'warehouses': warehouses})


@login_required
def download_export(request, pk):
    export = get_object_or_404(ExportTask, pk=pk)
    if export.status == 'completed' and export.file_path:
        return FileResponse(
            open(export.file_path, 'rb'),
            as_attachment=True,
            filename=export.file_name,
        )
    messages.error(request, 'Файл еще не готов')
    return redirect('exports:export_list')
