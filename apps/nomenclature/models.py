from django.db import models
from apps.core.models import TimestampedModel


class BusinessLine(TimestampedModel):
    name = models.CharField(max_length=100, unique=True, verbose_name='Название')

    class Meta:
        verbose_name = 'Бизнес-направление'
        verbose_name_plural = 'Бизнес-направления'
        ordering = ['name']

    def __str__(self):
        return self.name


class ProductGroup(TimestampedModel):
    name = models.CharField(max_length=100, unique=True, verbose_name='Название')
    business_line = models.ForeignKey(
        BusinessLine,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        verbose_name='Бизнес-направление'
    )

    class Meta:
        verbose_name = 'Товарная группа'
        verbose_name_plural = 'Товарные группы'
        ordering = ['name']

    def __str__(self):
        return self.name


class SKU(TimestampedModel):
    exchange_code = models.IntegerField(unique=True, verbose_name='Код обмена')
    article = models.CharField(max_length=50, verbose_name='Артикул')
    name = models.CharField(max_length=500, verbose_name='Наименование')

    business_line = models.ForeignKey(
        BusinessLine,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name='Бизнес-направление'
    )
    collection = models.CharField(max_length=200, blank=True, verbose_name='Коллекция')
    series = models.CharField(max_length=200, blank=True, verbose_name='Серия')
    size = models.CharField(max_length=50, blank=True, verbose_name='Размер')
    price_segment = models.CharField(max_length=50, blank=True, verbose_name='Ценовой сегмент')
    shipping_place = models.CharField(max_length=100, blank=True, verbose_name='Место отгрузки')
    collection_year = models.IntegerField(null=True, blank=True, verbose_name='Год коллекции')

    product_group = models.ForeignKey(
        ProductGroup,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name='Товарная группа'
    )
    package_type = models.CharField(max_length=50, blank=True, verbose_name='Тип упаковки')
    standard_package_size = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        verbose_name='Размер стандартной упаковки'
    )
    box_package_size = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        verbose_name='Размер коробочной упаковки'
    )
    unit_of_measure = models.CharField(max_length=20, verbose_name='Единица измерения')
    unit_of_measure_ax = models.CharField(max_length=20, blank=True, verbose_name='Единица измерения АХ')

    colour = models.CharField(max_length=100, blank=True, verbose_name='Цвет')
    surface_type = models.CharField(max_length=50, blank=True, verbose_name='Тип поверхности')

    is_active = models.BooleanField(default=True, verbose_name='Активный')
    allowed_shipment_in_boxes = models.BooleanField(default=False, verbose_name='Отгрузка в коробках')
    flagship_collection = models.BooleanField(default=False, verbose_name='Флагманская коллекция')
    discontinued = models.BooleanField(default=False, verbose_name='Снят с производства')
    made_to_order = models.BooleanField(default=False, verbose_name='Под заказ')
    # Date the article started selling (from the ENS export). Used to classify a
    # SKU as a new product at the COMPANY level: fewer than 12 months between
    # this date and the period end means the SKU is a novelty. Empty value on an
    # active SKU means it is treated as a regular SKU.
    start_of_sales_date = models.DateField(
        null=True, blank=True, verbose_name='Дата начала продаж'
    )

    class Meta:
        verbose_name = 'SKU'
        verbose_name_plural = 'SKU'
        ordering = ['exchange_code']

    def __str__(self):
        return f"{self.exchange_code} - {self.name}"


class UnitRoundingSetting(TimestampedModel):
    """Per storage-unit rounding preference.

    When `round=True`, the safety stock, reorder point and max stock for ANY
    SKU whose `unit_of_measure` matches `unit` are rounded:
      - safety_stock & reorder_point -> ceiling to a whole unit;
      - max_stock -> multiple of the box (box_package_size), else whole unit.
    Units auto-added on every nomenclature reload (default round=False) so a
    newly-appeared unit never loses old settings and starts unchecked.
    """

    unit = models.CharField(
        max_length=50, unique=True, verbose_name='Единица хранения'
    )
    round = models.BooleanField(
        default=False, verbose_name='Округлять запасы до целых/кратно коробке'
    )

    class Meta:
        verbose_name = 'Округление по единице хранения'
        verbose_name_plural = 'Округление по единицам хранения'
        ordering = ['unit']

    def __str__(self):
        return f"{self.unit} ({'округлять' if self.round else 'не округлять'})"
