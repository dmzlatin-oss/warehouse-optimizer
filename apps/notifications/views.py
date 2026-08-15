from django.shortcuts import render, redirect
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from .models import NotificationTemplate, NotificationLog


@login_required
def notification_list(request):
    logs = NotificationLog.objects.select_related('template').all()[:50]
    return render(request, 'notifications/notification_list.html', {'logs': logs})


@login_required
def send_notification(request):
    if request.method == 'POST':
        template_id = request.POST.get('template_id')
        recipient = request.POST.get('recipient')
        
        template = NotificationTemplate.objects.get(id=template_id)
        
        NotificationLog.objects.create(
            template=template,
            recipient=recipient,
            subject=template.subject,
            body=template.body_template,
            status='pending',
        )
        
        messages.success(request, 'Уведомление отправлено')
        return redirect('notifications:notification_list')
    
    templates = NotificationTemplate.objects.filter(is_active=True)
    return render(request, 'notifications/send_notification.html', {'templates': templates})
