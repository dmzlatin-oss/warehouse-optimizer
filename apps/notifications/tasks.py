from celery import shared_task
from django.utils import timezone
import logging

logger = logging.getLogger(__name__)


@shared_task(bind=True)
def send_email_task(self, notification_log_id: int):
    """Send email notification."""
    from .models import NotificationLog
    from django.core.mail import send_mail
    
    log = NotificationLog.objects.get(id=notification_log_id)
    
    try:
        log.status = 'sending'
        log.save()
        
        send_mail(
            subject=log.subject,
            message=log.body,
            from_email='warehouse@example.com',
            recipient_list=[log.recipient],
            fail_silently=False,
        )
        
        log.status = 'sent'
        log.sent_at = timezone.now()
        log.save()
        
    except Exception as e:
        log.status = 'failed'
        log.error_message = str(e)
        log.save()
        logger.error(f"Email send failed: {e}")
        raise


@shared_task(bind=True)
def send_telegram_task(self, notification_log_id: int):
    """Send Telegram notification."""
    from .models import NotificationLog
    
    log = NotificationLog.objects.get(id=notification_log_id)
    
    try:
        log.status = 'sending'
        log.save()
        
        # TODO: Implement Telegram bot integration
        # import requests
        # bot_token = settings.TELEGRAM_BOT_TOKEN
        # chat_id = log.recipient
        # requests.post(f'https://api.telegram.org/bot{bot_token}/sendMessage', 
        #               json={'chat_id': chat_id, 'text': log.body})
        
        log.status = 'sent'
        log.sent_at = timezone.now()
        log.save()
        
    except Exception as e:
        log.status = 'failed'
        log.error_message = str(e)
        log.save()
        logger.error(f"Telegram send failed: {e}")
        raise
