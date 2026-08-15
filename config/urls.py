from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from django.shortcuts import redirect
from django.views.static import serve

urlpatterns = [
    path('admin/', admin.site.urls),
    path('accounts/login/', auth_views.LoginView.as_view(template_name='registration/login.html'), name='login'),
    path('accounts/logout/', auth_views.LogoutView.as_view(), name='logout'),
    path('', include('apps.analytics.urls')),
    path('warehouses/', include('apps.warehouses.urls')),
    path('nomenclature/', include('apps.nomenclature.urls')),
    path('assortment/', include('apps.assortment.urls')),
    path('storage-standards/', include('apps.storage_standards.urls')),
    path('exports/', include('apps.exports.urls')),
    path('notifications/', include('apps.notifications.urls')),
    path('settings/', include('apps.core.urls')),
]

# Serve static and media directly. In this single-machine build we avoid the
# DEBUG-gated django.conf.urls.static helper so the dev server keeps serving
# assets even with DEBUG=False (no collectstatic required).
urlpatterns += [
    path('static/<path:path>', serve, {'document_root': settings.STATIC_ROOT}),
    path('media/<path:path>', serve, {'document_root': settings.MEDIA_ROOT}),
]
