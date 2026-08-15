from django.db import models
from apps.core.models import TimestampedModel


class ExportTask(TimestampedModel):
    FORMAT_CHOICES = [
        ('xlsx', 'Excel'),
        ('pdf', 'PDF'),
    ]

    STATUS_CHOICES = [
        ('pending', 'Ожидает'),
        ('running', 'Генерируется'),
        ('completed', 'Готов'),
        ('failed', 'Ошибка'),
    ]

    export_type = models.CharField(max_length=50, verbose_name='Тип экспорта')
    format = models.CharField(max_length=10, choices=FORMAT_CHOICES, verbose_name='Формат')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending', verbose_name='Статус')
    params = models.JSONField(default=dict, verbose_name='Параметры')
    file_path = models.CharField(max_length=500, blank=True, verbose_name='Путь к файлу')
    file_name = models.CharField(max_length=200, blank=True, verbose_name='Имя файла')
    triggered_by = models.ForeignKey(
        'core.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name='Запустил'
    )
    error_message = models.TextField(blank=True, verbose_name='Ошибка')

    class Meta:
        verbose_name = 'Задача экспорта'
        verbose_name_plural = 'Задачи экспорта'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.export_type} ({self.get_format_display()}) - {self.get_status_display()}"
