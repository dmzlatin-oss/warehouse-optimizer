from django.db import models
from apps.core.models import TimestampedModel


class Division(TimestampedModel):
    """A business division (Балт и СПб, Екатеринбург, ...).

    Warehouses keep their `division` as a plain string because a lot of the
    reporting SQL groups and filters on that column directly. This table is the
    registry that turns those strings into real records, so access rights can be
    granted per division and every warehouse of that division is covered at once.
    """
    name = models.CharField(max_length=100, unique=True, verbose_name='Название')
    description = models.TextField(blank=True, verbose_name='Описание')
    is_active = models.BooleanField(default=True, verbose_name='Активно')

    class Meta:
        verbose_name = 'Подразделение'
        verbose_name_plural = 'Подразделения'
        ordering = ['name']

    def __str__(self):
        return self.name

    @property
    def warehouse_count(self):
        return self.warehouses.count()


class Warehouse(TimestampedModel):
    name = models.CharField(max_length=200, verbose_name='Название')
    code = models.CharField(max_length=20, unique=True, verbose_name='Код')
    division = models.CharField(max_length=100, verbose_name='Дивизион')
    address = models.TextField(blank=True, verbose_name='Адрес')
    timezone = models.CharField(max_length=50, default='Europe/Moscow', verbose_name='Часовой пояс')
    is_active = models.BooleanField(default=True, verbose_name='Активен')

    # Optional link to the Division registry. Kept nullable and not enforced so
    # the existing string-based reporting SQL keeps working unchanged.
    division_ref = models.ForeignKey(
        Division, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='warehouses', verbose_name='Подразделение (справочник)',
    )

    class Meta:
        verbose_name = 'Склад'
        verbose_name_plural = 'Склады'
        ordering = ['name']

    def __str__(self):
        return self.name