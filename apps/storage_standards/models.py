from django.db import models
from apps.core.models import TimestampedModel


class StorageStandardParams(TimestampedModel):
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
    service_level = models.DecimalField(
        max_digits=5, decimal_places=2, default=95.00,
        verbose_name='Уровень сервиса (%)'
    )
    lead_time_days = models.PositiveIntegerField(default=21, verbose_name='Lead Time (дни)')
    coverage_period_days = models.PositiveIntegerField(default=45, verbose_name='Период покрытия (дни)')

    class Meta:
        verbose_name = 'Параметры нормативов'
        verbose_name_plural = 'Параметры нормативов'
        unique_together = ['warehouse', 'sku']

    def __str__(self):
        return f"{self.sku} - LT:{self.lead_time_days}d, SL:{self.service_level}%"


class ForecastResult(TimestampedModel):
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
    model_name = models.CharField(max_length=50, verbose_name='Модель')
    wape = models.DecimalField(max_digits=8, decimal_places=4, verbose_name='WAPE')
    forecast_month1 = models.DecimalField(max_digits=12, decimal_places=3, default=0, verbose_name='Прогноз 1 мес')
    forecast_month2 = models.DecimalField(max_digits=12, decimal_places=3, default=0, verbose_name='Прогноз 2 мес')
    forecast_month3 = models.DecimalField(max_digits=12, decimal_places=3, default=0, verbose_name='Прогноз 3 мес')
    calculation_run = models.ForeignKey(
        'core.CalculationRun',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name='Журнал расчета'
    )

    class Meta:
        verbose_name = 'Результат прогноза'
        verbose_name_plural = 'Результаты прогнозов'
        indexes = [
            models.Index(fields=['warehouse', 'sku']),
        ]

    def __str__(self):
        return f"{self.sku} - {self.model_name} (WAPE: {self.wape})"


class StorageStandard(TimestampedModel):
    SAFETY_STOCK_METHODS = [
        ('parametric', 'Параметрический'),
        ('empirical', 'Эмпирический'),
        ('starter', 'Стартовый'),
    ]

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
    forecast_model = models.CharField(max_length=50, verbose_name='Модель прогноза')
    safety_stock_method = models.CharField(
        max_length=20, choices=SAFETY_STOCK_METHODS, verbose_name='Метод Safety Stock'
    )
    safety_stock = models.DecimalField(max_digits=12, decimal_places=3, verbose_name='Safety Stock')
    reorder_point = models.DecimalField(max_digits=12, decimal_places=3, verbose_name='Точка заказа (ROP)')
    max_stock = models.DecimalField(max_digits=12, decimal_places=3, verbose_name='Макс. норматив')
    max_stock_rounded = models.DecimalField(max_digits=12, decimal_places=3, verbose_name='Макс. норматив (округл.)')
    is_new_product = models.BooleanField(default=False, verbose_name='Новинка')
    starter_standard = models.DecimalField(
        max_digits=12, decimal_places=3, null=True, blank=True,
        verbose_name='Стартовый норматив'
    )
    transition_date = models.DateField(null=True, blank=True, verbose_name='Дата перехода на стандарт')
    calculation_run = models.ForeignKey(
        'core.CalculationRun',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name='Журнал расчета'
    )

    class Meta:
        verbose_name = 'Норматив хранения'
        verbose_name_plural = 'Нормативы хранения'
        indexes = [
            models.Index(fields=['warehouse', 'sku']),
        ]


class AssortmentStandard(TimestampedModel):
    """Storage-standards view of one SKU in a task.

    NOTE: the matrix decision (selected / auto_selected / manually_corrected)
    is owned by AssortmentResultItem (the single source of truth). This model
    only references it via `result_item` — it never stores its own copy of the
    matrix, which previously caused silent desync between the two tables.
    """
    task = models.ForeignKey(
        'assortment.AssortmentTask',
        on_delete=models.CASCADE,
        related_name='standards',
        verbose_name='Задача оптимизации'
    )
    sku = models.ForeignKey(
        'nomenclature.SKU',
        on_delete=models.CASCADE,
        verbose_name='SKU'
    )
    result_item = models.ForeignKey(
        'assortment.AssortmentResultItem',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='standards',
        verbose_name='Строка результата (SSOT матрицы)'
    )
    # Demand analysis
    demand_type = models.CharField(max_length=20, blank=True, verbose_name='Тип спроса')
    demand_value = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name='Значение спроса')
    demand_share = models.DecimalField(max_digits=5, decimal_places=2, default=0, verbose_name='Доля спроса (%)')
    is_new = models.BooleanField(default=False, verbose_name='Новинка')
    abc_div = models.CharField(max_length=5, blank=True, verbose_name='ABC подразделение')
    # Demand analysis
    demand_type = models.CharField(max_length=20, blank=True, verbose_name='Тип спроса')
    adi = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name='ADI')
    cv2 = models.DecimalField(max_digits=10, decimal_places=4, default=0, verbose_name='CV²')
    # Forecast
    forecast_model = models.CharField(max_length=50, blank=True, verbose_name='Модель прогноза')
    mape = models.DecimalField(max_digits=8, decimal_places=2, default=0, verbose_name='MAPE %')
    forecast_m1 = models.DecimalField(max_digits=12, decimal_places=3, default=0, verbose_name='Прогноз мес.1')
    forecast_m2 = models.DecimalField(max_digits=12, decimal_places=3, default=0, verbose_name='Прогноз мес.2')
    forecast_m3 = models.DecimalField(max_digits=12, decimal_places=3, default=0, verbose_name='Прогноз мес.3')
    # Standards
    safety_stock = models.DecimalField(max_digits=12, decimal_places=3, default=0, verbose_name='Страховой запас')
    reorder_point = models.DecimalField(max_digits=12, decimal_places=3, default=0, verbose_name='Точка заказа')
    max_stock = models.DecimalField(max_digits=12, decimal_places=3, default=0, verbose_name='Макс. запас')
    # Daily sales metrics
    avg_daily_sales = models.DecimalField(max_digits=12, decimal_places=3, default=0, verbose_name='Среднедн. продажи (факт)')
    avg_daily_forecast = models.DecimalField(max_digits=12, decimal_places=3, default=0, verbose_name='Среднедн. прогноз')
    # Total sales over the selected task period
    period_sales_qty = models.DecimalField(max_digits=14, decimal_places=3, default=0, verbose_name='Объём продаж за период (нат.)')
    period_revenue = models.DecimalField(max_digits=16, decimal_places=2, default=0, verbose_name='Выручка за период')
    # Parameters used in calculation
    lead_time_days = models.IntegerField(default=21, verbose_name='Lead Time (дни)')
    coverage_period_days = models.IntegerField(default=45, verbose_name='Период покрытия (дни)')
    # Safety stock calculation method (how SS was derived)
    SS_METHOD_CHOICES = [
        ('statistical', 'Статистический (параметрический)'),
        ('empirical', 'Эмпирический'),
        ('none', 'Не рассчитан'),
    ]
    ss_method = models.CharField(max_length=20, choices=SS_METHOD_CHOICES, default='none', verbose_name='Метод страхового запаса')
    # Packaging
    allowed_shipment_in_boxes = models.BooleanField(default=False, verbose_name='Разрешена коробочная отгрузка')
    standard_package_size = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name='Размер паллеты')
    box_package_size = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name='Размер коробки')
    # User correction
    comment = models.CharField(max_length=500, blank=True, default='', verbose_name='Комментарий')
    user_safety_stock = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True, verbose_name='SS (ручн.)')
    user_reorder_point = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True, verbose_name='ROP (ручн.)')
    user_max_stock = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True, verbose_name='Макс (ручн.)')

    class Meta:
        verbose_name = 'Норматив из оптимизации'
        verbose_name_plural = 'Нормативы из оптимизации'
        unique_together = ['task', 'sku']

    def __str__(self):
        return f"{self.sku} - SS:{self.safety_stock}, ROP:{self.reorder_point}"


class StorageStandardUserSettings(TimestampedModel):
    """Per-user UI/layout settings for the norms table (column order, visibility, widths, filters)."""
    user = models.ForeignKey(
        'core.User', on_delete=models.CASCADE, related_name='storage_standard_settings',
        verbose_name='Пользователь'
    )
    # Null task => global (applies to all tasks as fallback)
    task = models.ForeignKey(
        'assortment.AssortmentTask', on_delete=models.CASCADE, null=True, blank=True,
        related_name='storage_standard_settings', verbose_name='Задача оптимизации'
    )
    column_order = models.JSONField(default=list, blank=True, verbose_name='Порядок колонок')
    visible_columns = models.JSONField(default=list, blank=True, verbose_name='Видимые колонки')
    model_mape_columns = models.JSONField(default=list, blank=True, verbose_name='Видимые колонки матрицы моделей')
    model_mape_col_order = models.JSONField(default=list, blank=True, verbose_name='Порядок колонок матрицы моделей')
    model_mape_col_widths = models.JSONField(default=dict, blank=True, verbose_name='Ширина колонок матрицы моделей')
    column_widths = models.JSONField(default=dict, blank=True, verbose_name='Ширина колонок')
    active_filters = models.JSONField(default=list, blank=True, verbose_name='Активные фильтры')
    filter_values = models.JSONField(default=dict, blank=True, verbose_name='Значения фильтров')

    class Meta:
        verbose_name = 'Настройки таблицы нормативов (пользователь)'
        verbose_name_plural = 'Настройки таблицы нормативов (пользователи)'
        unique_together = ['user', 'task']

    def __str__(self):
        scope = self.task_id or 'global'
        return f"Settings user={self.user_id} task={scope}"


class AssortmentModelMape(TimestampedModel):
    """Per-SKU MAPE for each forecasting model, used by the model-comparison matrix."""

    task = models.ForeignKey(
        'assortment.AssortmentTask', on_delete=models.CASCADE,
        related_name='model_mapes', verbose_name='Задача оптимизации'
    )
    sku = models.ForeignKey(
        'nomenclature.SKU', on_delete=models.CASCADE, verbose_name='SKU'
    )
    model = models.CharField(max_length=50, verbose_name='Модель прогноза')
    mape = models.FloatField(default=0, verbose_name='MAPE %')

    class Meta:
        verbose_name = 'MAPE модели по SKU'
        verbose_name_plural = 'MAPE моделей по SKU'
        unique_together = ['task', 'sku', 'model']
        indexes = [
            models.Index(fields=['task', 'sku']),
            models.Index(fields=['task', 'model']),
        ]

    def __str__(self):
        return f"Mape task={self.task_id} sku={self.sku_id} {self.model}={self.mape}"
