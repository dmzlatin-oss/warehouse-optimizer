from django.db import models
from apps.core.models import TimestampedModel


class StockLevel(TimestampedModel):
    division = models.CharField(
        max_length=100, verbose_name='Подразделение',
        help_text='Подразделение (дивизион), к которому относятся остатки.',
    )
    sku = models.ForeignKey(
        'nomenclature.SKU',
        on_delete=models.CASCADE,
        verbose_name='SKU'
    )
    date = models.DateField(verbose_name='Дата')
    stock_quantity = models.DecimalField(max_digits=12, decimal_places=3, verbose_name='Остаток')
    # True for rows auto-filled by forward-fill (gap filling) vs real imported data.
    is_filled = models.BooleanField(default=False, verbose_name='Заполнено автоматически')

    class Meta:
        verbose_name = 'Уровень запаса'
        verbose_name_plural = 'Уровни запасов'
        indexes = [
            models.Index(fields=['division', 'sku', 'date']),
            models.Index(fields=['date']),
            models.Index(fields=['is_filled']),
        ]

    def __str__(self):
        return f"{self.sku} - {self.stock_quantity} ({self.date})"
