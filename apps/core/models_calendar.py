from django.db import models


class ProductionCalendar(TimestampedModel):
    warehouse = models.ForeignKey(
        'warehouses.Warehouse',
        on_delete=models.CASCADE,
        verbose_name='Склад'
    )
    date = models.DateField(verbose_name='Дата')
    is_work_day = models.BooleanField(default=True, verbose_name='Рабочий день')
    comment = models.CharField(max_length=200, blank=True, verbose_name='Комментарий')

    class Meta:
        verbose_name = 'Производственный календарь'
        verbose_name_plural = 'Производственные календари'
        unique_together = ['warehouse', 'date']
        ordering = ['date']

    def __str__(self):
        return f"{self.warehouse} - {self.date} ({'Рабочий' if self.is_work_day else 'Выходной'})"
