from django.urls import path
from . import views

app_name = 'analytics'

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path('api/dashboard/', views.dashboard_api, name='dashboard_api'),
    path('api/division/', views.division_api, name='division_api'),
    path('api/alerts/sku/', views.dashboard_alert_sku, name='alert_sku'),
    path('api/kpi/', views.kpi_api, name='kpi_api'),
    path('api/series/', views.series_suggest, name='series_suggest'),
]
