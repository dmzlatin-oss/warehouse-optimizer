"""Excel export generators."""
import os
from datetime import datetime
import openpyxl
from openpyxl.styles import Font, Alignment, PatternFill


def generate_standards_excel(warehouse_id: int, export_type: str) -> str:
    """Generate Excel file with storage standards."""
    from apps.storage_standards.models import StorageStandard
    from apps.warehouses.models import Warehouse
    
    warehouse = Warehouse.objects.get(id=warehouse_id) if warehouse_id else None
    
    # Create workbook
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Нормативы хранения'
    
    # Header style
    header_font = Font(bold=True, color='FFFFFF')
    header_fill = PatternFill(start_color='4472C4', end_color='4472C4', fill_type='solid')
    
    # Headers
    headers = [
        'SKU Код', 'Наименование', 'Бизнес-направление', 'Товарная группа',
        'Модель прогноза', 'Метод SS', 'Safety Stock', 'ROP', 'Макс. норматив',
        'Макс. (округл.)', 'Новинка'
    ]
    
    for col, header in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col, value=header)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal='center')
    
    # Data
    queryset = StorageStandard.objects.select_related('sku', 'sku__business_line', 'sku__product_group')
    if warehouse:
        queryset = queryset.filter(warehouse=warehouse)
    
    for row_idx, standard in enumerate(queryset, 2):
        ws.cell(row=row_idx, column=1, value=standard.sku.exchange_code)
        ws.cell(row=row_idx, column=2, value=standard.sku.name)
        ws.cell(row=row_idx, column=3, value=str(standard.sku.business_line or ''))
        ws.cell(row=row_idx, column=4, value=str(standard.sku.product_group or ''))
        ws.cell(row=row_idx, column=5, value=standard.forecast_model)
        ws.cell(row=row_idx, column=6, value=standard.safety_stock_method)
        ws.cell(row=row_idx, column=7, value=float(standard.safety_stock))
        ws.cell(row=row_idx, column=8, value=float(standard.reorder_point))
        ws.cell(row=row_idx, column=9, value=float(standard.max_stock))
        ws.cell(row=row_idx, column=10, value=float(standard.max_stock_rounded))
        ws.cell(row=row_idx, column=11, value='Да' if standard.is_new_product else 'Нет')
    
    # Auto-fit columns
    for column in ws.columns:
        max_length = 0
        column_letter = column[0].column_letter
        for cell in column:
            try:
                if len(str(cell.value)) > max_length:
                    max_length = len(str(cell.value))
            except:
                pass
        ws.column_dimensions[column_letter].width = min(max_length + 2, 50)
    
    # Save file
    media_dir = 'media/exports'
    os.makedirs(media_dir, exist_ok=True)
    
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    filename = f'standards_{export_type}_{timestamp}.xlsx'
    file_path = os.path.join(media_dir, filename)
    
    wb.save(file_path)
    
    return file_path
