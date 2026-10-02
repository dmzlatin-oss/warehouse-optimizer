from django.contrib.auth.models import AbstractUser, Group, Permission
from django.db import models


class TimestampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Дата создания')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='Дата обновления')

    class Meta:
        abstract = True


class User(AbstractUser):
    warehouse = models.ForeignKey(
        'warehouses.Warehouse',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name='Основной склад'
    )
    divisions = models.ManyToManyField(
        'warehouses.Division',
        blank=True,
        related_name='users',
        verbose_name='Подразделения',
        help_text='Подразделения, данные которых доступны пользователю. '
                  'Пусто = нет доступа к оптимизации и нормативам.',
    )
    groups = models.ManyToManyField(
        Group,
        verbose_name='Группы',
        blank=True,
        help_text='The groups this user belongs to.',
        related_name='core_users',
        related_query_name='core_user',
    )
    user_permissions = models.ManyToManyField(
        Permission,
        verbose_name='Права пользователя',
        blank=True,
        help_text='Specific permissions for this user.',
        related_name='core_users',
        related_query_name='core_user',
    )

    class Meta:
        verbose_name = 'Пользователь'
        verbose_name_plural = 'Пользователи'


class SystemSetting(TimestampedModel):
    SCOPE_CHOICES = [
        ('global', 'Глобальная'),
        ('warehouse', 'По складу'),
        ('group', 'По товарной группе'),
        ('sku', 'По SKU'),
    ]

    key = models.CharField(max_length=100, verbose_name='Параметр')
    value = models.JSONField(verbose_name='Значение')
    scope = models.CharField(max_length=20, choices=SCOPE_CHOICES, default='global', verbose_name='Область')
    warehouse = models.ForeignKey(
        'warehouses.Warehouse',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        verbose_name='Склад'
    )
    product_group = models.CharField(max_length=100, blank=True, verbose_name='Товарная группа')
    sku = models.ForeignKey(
        'nomenclature.SKU',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        verbose_name='SKU'
    )
    description = models.TextField(blank=True, verbose_name='Описание')

    class Meta:
        verbose_name = 'Системная настройка'
        verbose_name_plural = 'Системные настройки'
        unique_together = ['key', 'scope', 'warehouse', 'product_group', 'sku']

    def __str__(self):
        return f"{self.key} = {self.value} ({self.get_scope_display()})"


class CalculationRun(TimestampedModel):
    RUN_TYPE_CHOICES = [
        ('assortment', 'Оптимизация ассортиментной матрицы'),
        ('storage_standards', 'Расчет нормативов хранения'),
        ('forecast', 'Прогнозирование спроса'),
    ]

    STATUS_CHOICES = [
        ('pending', 'Ожидает'),
        ('running', 'Выполняется'),
        ('completed', 'Завершен'),
        ('failed', 'Ошибка'),
    ]

    run_type = models.CharField(max_length=30, choices=RUN_TYPE_CHOICES, verbose_name='Тип расчета')
    warehouse = models.ForeignKey(
        'warehouses.Warehouse',
        on_delete=models.CASCADE,
        verbose_name='Склад'
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending', verbose_name='Статус')
    params = models.JSONField(default=dict, verbose_name='Параметры')
    params_hash = models.CharField(max_length=64, blank=True, verbose_name='Хэш параметров')
    summary = models.JSONField(default=dict, verbose_name='Результат')
    triggered_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name='Запустил'
    )
    started_at = models.DateTimeField(null=True, blank=True, verbose_name='Начало')
    completed_at = models.DateTimeField(null=True, blank=True, verbose_name='Завершение')
    error_message = models.TextField(blank=True, verbose_name='Сообщение об ошибке')

    class Meta:
        verbose_name = 'Журнал расчета'
        verbose_name_plural = 'Журналы расчетов'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.get_run_type_display()} - {self.warehouse} ({self.get_status_display()})"


class ProductionCalendar(TimestampedModel):
    division = models.CharField(max_length=100, default='', verbose_name='Подразделение')
    date = models.DateField(verbose_name='Дата')
    is_work_day = models.BooleanField(default=True, verbose_name='Рабочий день')
    comment = models.CharField(max_length=200, blank=True, verbose_name='Комментарий')

    class Meta:
        verbose_name = 'Производственный календарь'
        verbose_name_plural = 'Производственные календари'
        unique_together = ['division', 'date']
        ordering = ['date']

    def __str__(self):
        return f"{self.division} - {self.date} ({'Рабочий' if self.is_work_day else 'Выходной'})"
