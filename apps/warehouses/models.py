from django.db import models
from apps.core.models import TimestampedModel


class Warehouse(TimestampedModel):
    name = models.CharField(max_length=200, verbose_name='Название')
    code = models.CharField(max_length=20, unique=True, verbose_name='Код')
    division = models.CharField(max_length=100, verbose_name='Дивизион')
    address = models.TextField(blank=True, verbose_name='Адрес')
    timezone = models.CharField(max_length=50, default='Europe/Moscow', verbose_name='Часовой пояс')
    is_active = models.BooleanField(default=True, verbose_name='Активен')

    class Meta:
        verbose_name = 'Склад'
        verbose_name_plural = 'Склады'
        ordering = ['name']

    def __str__(self):
        return self.name
