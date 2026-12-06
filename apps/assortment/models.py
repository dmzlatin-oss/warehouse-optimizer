from django.db import models
from apps.core.models import TimestampedModel


class AssortmentTask(TimestampedModel):
    STATUS_CHOICES = [
        ('pending', 'Ожидает'),
        ('running', 'Выполняется'),
        ('completed', 'Завершен'),
        ('failed', 'Ошибка'),
    ]

    CRITERION_CHOICES = [
        ('orders', 'Количество заказов'),
        ('quantity', 'Объем продаж'),
        ('revenue', 'Выручка'),
        ('profit', 'Валовая прибыль'),
    ]

    warehouse = models.ForeignKey(
        'warehouses.Warehouse',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        verbose_name='Склад'
    )
    division = models.CharField(max_length=100, blank=True, verbose_name='Подразделение')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending', verbose_name='Статус')
    target_coverage = models.DecimalField(
        max_digits=5, decimal_places=2, default=95.00,
        verbose_name='Целевой уровень покрытия (%)'
    )
    optimization_criterion = models.CharField(
        max_length=20, choices=CRITERION_CHOICES, default='orders',
        verbose_name='Критерий оптимизации'
    )
    params = models.JSONField(default=dict, verbose_name='Параметры')
    result = models.JSONField(null=True, blank=True, verbose_name='Результат')
    model_comparison = models.JSONField(
        null=True, blank=True, verbose_name='Сравнение моделей прогноза'
    )
    calculation_run = models.ForeignKey(
        'core.CalculationRun',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name='Журнал расчета'
    )
    created_by = models.ForeignKey(
        'core.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_assortment_tasks',
        verbose_name='Создатель'
    )
    started_at = models.DateTimeField(null=True, blank=True, verbose_name='Начало')
    completed_at = models.DateTimeField(null=True, blank=True, verbose_name='Завершение')

    class Meta:
        verbose_name = 'Задача оптимизации ассортимента'
        verbose_name_plural = 'Задачи оптимизации ассортимента'
        ordering = ['-created_at']

    def __str__(self):
        return f"Оптимизация {self.warehouse} - {self.get_status_display()}"


class AssortmentResultItem(TimestampedModel):
    task = models.ForeignKey(
        AssortmentTask,
        on_delete=models.CASCADE,
        related_name='items',
        verbose_name='Задача'
    )
    sku = models.ForeignKey(
        'nomenclature.SKU',
        on_delete=models.CASCADE,
        verbose_name='SKU'
    )
    selected = models.BooleanField(default=False, verbose_name='Включен в матрицу')
    auto_selected = models.BooleanField(default=False, verbose_name='Автоматический выбор')
    # Core significance, read from a PARALLEL sweep of the matrix target (95..40 in
    # steps of 5) that runs alongside the calculation and never touches it. Value is
    # the LOWEST target at which the article enters the matrix: an article that makes
    # it in at 40% is core and carries a large share of demand on its own, while one
    # that only appears at 95% is interchangeable and is needed only to close the
    # last few points of coverage. Lower = more important.
    #
    # Blank means the sweep has not been run for this document yet - which is the
    # normal case, and must not be mistaken for "unimportant".
    core_significance = models.PositiveSmallIntegerField(
        null=True, blank=True, default=None,
        verbose_name='Значимость (порт входа в матрицу, %)')
    core_significance_base = models.PositiveSmallIntegerField(
        null=True, blank=True, default=None,
        verbose_name='Значимость: база покрытия (%)')
    demand_value = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name='Значение спроса')
    demand_share = models.DecimalField(max_digits=5, decimal_places=2, default=0, verbose_name='Доля спроса (%)')
    # Local demand index: how strongly this SKU sells in the selected division
    # compared to the same SKU across the whole group of companies, within the
    # same (series, product_group, size) combination.
    #
    #   index = share_in_division / share_in_group
    #
    # 1.0  = division sells this SKU exactly like the group average
    # > 1.0 = division sells this SKU better than average (local speciality)
    # < 1.0 = division sells this SKU worse than average
    #
    # null means one of:
    #   - SKU has no sales in the division but has sales in the group
    #     (rendered as a dash, dark-red background — bad indicator)
    #   - SKU has no sales in the group at all (rendered as a dash, no colour)
    local_demand_index = models.DecimalField(
        max_digits=6, decimal_places=2,
        null=True, blank=True, default=None,
        verbose_name='Индекс локального спроса'
    )
    comment = models.CharField(max_length=500, blank=True, default='', verbose_name='Комментарий')
    # Snapshot of SKU.is_active taken when the document was calculated.
    #
    # The active-assortment count must come from the DOCUMENT, not from the
    # nomenclature: SKU.is_active changes over time (an article is retired or
    # added), so reading it live would make an old document report a different
    # number every time it is opened. Stored per row, it freezes the figure that
    # was true at calculation time.
    is_active_assortment = models.BooleanField(
        default=False, verbose_name='Активный ассортимент (на момент расчёта)'
    )
    # Причина, по которой артикул НЕ вошёл в матрицу (для SKU со selected=False).
    # Определяется двойным прогоном CP-SAT: A (после min_sales, с выбросами) и
    # B (очищенная, после IQR). Приоритет причин:
    #   inactive      — не активный / снятый с производства
    #   min_cut       — число реализаций < min_sales_count
    #   new_cut       — активная новинка при include_new=False
    #   iqr_cut       — вошёл в прогон A, но не в B (исключён именно сглаживанием)
    #   not_selected  — прошёл все отборы, но не выбран оптимизатором
    # Для SKU со selected=True поле пустое.
    exclusion_reason = models.CharField(
        max_length=16, blank=True, default='',
        verbose_name='Причина исключения из матрицы')

    class Meta:
        verbose_name = 'Результат оптимизации'
        verbose_name_plural = 'Результаты оптимизации'
        indexes = [
            models.Index(fields=['task', 'selected']),
        ]

    def __str__(self):
        return f"{self.sku} - {'Включен' if self.selected else 'Исключен'}"


class AssortmentUserSettings(TimestampedModel):
    """Per-user UI/layout settings for the assortment task table (column order, visibility, widths, filters)."""
    user = models.ForeignKey(
        'core.User', on_delete=models.CASCADE, related_name='assortment_settings',
        verbose_name='Пользователь'
    )
    # Null task => global (applies to all tasks as fallback)
    task = models.ForeignKey(
        AssortmentTask, on_delete=models.CASCADE, null=True, blank=True,
        related_name='user_settings', verbose_name='Задача оптимизации'
    )
    column_order = models.JSONField(default=list, blank=True, verbose_name='Порядок колонок')
    visible_columns = models.JSONField(default=list, blank=True, verbose_name='Видимые колонки')
    column_widths = models.JSONField(default=dict, blank=True, verbose_name='Ширина колонок')
    active_filters = models.JSONField(default=list, blank=True, verbose_name='Активные фильтры')
    filter_values = models.JSONField(default=dict, blank=True, verbose_name='Значения фильтров')

    class Meta:
        verbose_name = 'Настройки таблицы ассортимента (пользователь)'
        verbose_name_plural = 'Настройки таблицы ассортимента (пользователи)'
        unique_together = ['user', 'task']

    def __str__(self):
        scope = self.task_id or 'global'
        return f"Assort settings user={self.user_id} task={scope}"


class AssortmentCompareUserSettings(TimestampedModel):
    """Per-user UI/layout settings for the version-comparison page (nomenclature columns, indicators, filters)."""
    user = models.ForeignKey(
        'core.User', on_delete=models.CASCADE, related_name='compare_settings',
        verbose_name='Пользователь'
    )
    # Null task => global (applies to all tasks as fallback)
    task = models.ForeignKey(
        AssortmentTask, on_delete=models.CASCADE, null=True, blank=True,
        related_name='compare_user_settings', verbose_name='Задача оптимизации'
    )
    column_order = models.JSONField(default=list, blank=True, verbose_name='Порядок колонок номенклатуры')
    visible_columns = models.JSONField(default=list, blank=True, verbose_name='Видимые колонки номенклатуры')
    indicators = models.JSONField(default=list, blank=True, verbose_name='Выбранные показатели сравнения')
    filter_values = models.JSONField(default=dict, blank=True, verbose_name='Значения фильтров')

    class Meta:
        verbose_name = 'Настройки сравнения версий (пользователь)'
        verbose_name_plural = 'Настройки сравнения версий (пользователи)'
        unique_together = ['user', 'task']

    def __str__(self):
        scope = self.task_id or 'global'
        return f"Compare settings user={self.user_id} task={scope}"
