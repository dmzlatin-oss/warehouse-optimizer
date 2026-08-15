from celery import shared_task
from django.utils import timezone
import os
import logging

logger = logging.getLogger(__name__)


@shared_task(bind=True)
def generate_excel_export_task(self, export_id: int):
    """Generate Excel export file."""
    from .models import ExportTask
    from .generators import generate_standards_excel
    
    export = ExportTask.objects.get(id=export_id)
    
    try:
        export.status = 'running'
        export.save()
        
        # Generate file
        warehouse_id = export.params.get('warehouse_id')
        file_path = generate_standards_excel(warehouse_id, export.export_type)
        
        export.file_path = file_path
        export.file_name = os.path.basename(file_path)
        export.status = 'completed'
        export.save()
        
        logger.info(f"Export completed: {export_id}")
        
    except Exception as e:
        export.status = 'failed'
        export.error_message = str(e)
        export.save()
        logger.error(f"Export failed: {e}")
        raise
