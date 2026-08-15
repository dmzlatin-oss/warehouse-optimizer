from django.db import models
from apps.core.models import TimestampedModel


class NotificationTemplate(TimestampedModel):
    CHANNEL_CHOICES = [
        ('email', 'Email'),
        ('telegram', 'Telegram'),
    ]

    name = models.CharField(max_length=100, verbose_name='Название')
    channel = models.CharField(max_length=20, choices=CHANNEL_CHOICES, verbose_name='Канал')
    subject = models.CharField(max_length=200, blank=True, verbose_name='Тема (для email)')
    body_template = models.TextField(verbose_name='Шаблон сообщения')
    is_active = models.BooleanField(default=True, verbose_name='Активен')

    class Meta:
        verbose_name = 'Шаблон уведомления'
        verbose_name_plural = 'Шаблоны уведомлений'

    def __str__(self):
        return f"{self.name} ({self.get_channel_display()})"


class NotificationLog(TimestampedModel):
    STATUS_CHOICES = [
        ('pending', 'Ожидает'),
        ('sent', 'Отправлено'),
        ('failed', 'Ошибка'),
    ]

    template = models.ForeignKey(
        NotificationTemplate,
        on_delete=models.CASCADE,
        verbose_name='Шаблон'
    )
    recipient = models.CharField(max_length=200, verbose_name='Получатель')
    subject = models.CharField(max_length=200, blank=True, verbose_name='Тема')
    body = models.TextField(verbose_name='Текст сообщения')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending', verbose_name='Статус')
    error_message = models.TextField(blank=True, verbose_name='Ошибка')
    sent_at = models.DateTimeField(null=True, blank=True, verbose_name='Отправлено')

    class Meta:
        verbose_name = 'Лог уведомления'
        verbose_name_plural = 'Логи уведомлений'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.recipient} - {self.get_status_display()}"
