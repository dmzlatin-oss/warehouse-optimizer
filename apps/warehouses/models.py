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
    # 1C id of the division, supplied by the warehouse export. Stable across
    # renames; used to link warehouses to their division by code, not by name.
    division_id = models.BigIntegerField(
        null=True, blank=True, unique=True,
        verbose_name='ID подразделения в 1С',
    )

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

    # "Головное подразделение" -- ручное назначение (по умолчанию равно
    # division). Хранится и строкой (как division, для отчётного SQL), и FK
    # на справочник (для выбора в UI/админке). Импортёр НЕ перезаписывает
    # это поле при повторной загрузке справочника.
    head_division = models.CharField(
        max_length=100, blank=True, default='',
        verbose_name='Головное подразделение',
    )
    head_division_ref = models.ForeignKey(
        Division, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='head_warehouses',
        verbose_name='Головное подразделение (справочник)',
    )

    # --- Identifiers taken from the 1C warehouse export -------------------
    # The export supplies its own warehouse_id / division_id. They are the
    # STABLE keys: unlike the display name they do not change when a warehouse
    # is renamed, and unlike the old ordinal code they do not shift when a row
    # is inserted into the file. The user's rule is "take the latest code" when
    # 1C still carries an old duplicate of the same warehouse, so the importer
    # keeps the highest id seen for a name.
    warehouse_id = models.BigIntegerField(
        null=True, blank=True, unique=True,
        verbose_name='ID склада в 1С',
    )
    division_id = models.BigIntegerField(
        null=True, blank=True,
        verbose_name='ID подразделения в 1С',
    )

    class Meta:
        verbose_name = 'Склад'
        verbose_name_plural = 'Склады'
        ordering = ['name']

    def __str__(self):
        return self.name