from django.urls import path
from . import views

app_name = 'core'

urlpatterns = [
    path('', views.settings_list, name='settings_list'),
    path('lead-time/', views.lead_time_settings, name='lead_time_settings'),
    path('coverage-period/', views.coverage_period_settings, name='coverage_period_settings'),
    path('calendar/', views.production_calendar, name='production_calendar'),
    path('calendar/<str:division>/', views.production_calendar, name='production_calendar_division'),
    path('thresholds/', views.threshold_settings, name='threshold_settings'),
    path('forecast-models/', views.forecast_models_settings, name='forecast_models_settings'),
    path('stock/refresh/', views.stock_refresh, name='stock_refresh'),
    path('sales/refresh/', views.sales_refresh, name='sales_refresh'),
    path('stock/refresh-auto/', views.stock_refresh_auto, name='stock_refresh_auto'),
    path('sales/refresh-auto/', views.sales_refresh_auto, name='sales_refresh_auto'),
    path('nomenclature/refresh/', views.nomenclature_refresh, name='nomenclature_refresh'),
    path('warehouses/refresh/', views.warehouses_refresh, name='warehouses_refresh'),
    path('nomenclature/refresh-auto/', views.nomenclature_refresh_auto, name='nomenclature_refresh_auto'),
    path('warehouses/refresh-auto/', views.warehouses_refresh_auto, name='warehouses_refresh_auto'),
    path('notifications/', views.notification_settings, name='notification_settings'),
    path('unit-rounding/', views.unit_rounding_settings, name='unit_rounding_settings'),
]
