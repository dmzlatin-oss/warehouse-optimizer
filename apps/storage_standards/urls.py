from django.urls import path
from . import views

app_name = 'storage_standards'

urlpatterns = [
    path('', views.task_list, name='task_list'),
    path('<int:pk>/', views.task_detail, name='task_detail'),
    path('calculate/', views.run_calculation, name='run_calculation'),
    path('forecast/<int:sku_id>/', views.forecast_detail, name='forecast_detail'),
    path('from-assortment/<int:task_id>/', views.standards_from_assortment, name='standards_from_assortment'),
    path('from-assortment/<int:task_id>/api/', views.standards_calculation_api, name='standards_calculation_api'),
    path('from-assortment/<int:task_id>/calculate/', views.standards_calculate, name='standards_calculate'),
    path('from-assortment/<int:task_id>/model-comparison/', views.standards_model_comparison, name='standards_model_comparison'),
    path('from-assortment/<int:task_id>/model-mape/', views.standards_model_mape_api, name='standards_model_mape_api'),
    path('from-assortment/<int:task_id>/sales-forecast/', views.standards_sales_forecast_api, name='standards_sales_forecast_api'),
    path('from-assortment/<int:task_id>/filters/', views.standards_filter_options_api, name='standards_filter_options_api'),
    path('settings/', views.storage_standards_settings_api, name='settings_api'),
    path('settings/<int:task_id>/', views.storage_standards_settings_api, name='settings_task_api'),
]
