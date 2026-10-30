from django.db import models
from apps.core.models import TimestampedModel


class SalesHistory(TimestampedModel):
    warehouse = models.ForeignKey(
        'warehouses.Warehouse',
        on_delete=models.CASCADE,
        verbose_name='Склад'
    )
    sku = models.ForeignKey(
        'nomenclature.SKU',
        on_delete=models.CASCADE,
        verbose_name='SKU'
    )
    order_number = models.CharField(max_length=50, verbose_name='Номер заказа')
    date = models.DateField(verbose_name='Дата')
    channel = models.CharField(max_length=100, blank=True, verbose_name='Канал продаж')
    client_code = models.CharField(max_length=255, blank=True, verbose_name='Клиент')
    quantity = models.DecimalField(max_digits=12, decimal_places=3, verbose_name='Количество')
    revenue = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name='Выручка')
    gross_profit = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name='Валовая прибыль')

    class Meta:
        verbose_name = 'Запись продаж'
        verbose_name_plural = 'История продаж'
        indexes = [
            models.Index(fields=['warehouse', 'sku', 'date']),
            models.Index(fields=['date']),
            # distinct channel / channel__in filters (settings page, optimization)
            # run over the whole table; without this index they external-merge
            # to disk (~700ms on 230K rows).
            models.Index(fields=['channel']),
        ]

    def __str__(self):
        return f"{self.order_number} - {self.sku} ({self.date})"
