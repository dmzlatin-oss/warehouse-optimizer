from django.urls import path
from . import views
from . import compare

app_name = 'assortment'

urlpatterns = [
    path('', views.task_list, name='task_list'),
    path('compare/', compare.compare_versions, name='compare_versions'),
    path('compare/api/', compare.compare_api, name='compare_api'),
    path('compare/settings/', compare.compare_settings_api, name='compare_settings_api'),
    path('compare/settings/<int:task_id>/', compare.compare_settings_api, name='compare_settings_task_api'),
    path('results/', views.calculation_results, name='calculation_results'),
    path('results/<int:pk>/api/', views.calculation_results_api, name='calculation_results_api'),
    path('<int:pk>/', views.task_detail, name='task_detail'),
    path('<int:pk>/api/', views.task_detail_api, name='task_detail_api'),
    path('settings/', views.assortment_settings_api, name='settings_api'),
    path('settings/<int:task_id>/', views.assortment_settings_api, name='settings_task_api'),
    path('<int:pk>/filters/', views.task_filter_options_api, name='task_filter_options_api'),
    path('<int:pk>/sales/', views.task_sales_pivot_api, name='task_sales_pivot_api'),
    path('<int:pk>/stock/', views.task_stock_chart_api, name='task_stock_chart_api'),
    path('<int:pk>/toggle/', views.task_toggle_sku, name='task_toggle_sku'),
    path('<int:pk>/comment/', views.task_update_comment, name='task_update_comment'),
    path('<int:pk>/save_corrections/', views.task_save_corrections, name='task_save_corrections'),
    path('<int:pk>/delete/', views.task_delete, name='task_delete'),
    path('<int:pk>/recalculate/', views.task_recalculate, name='task_recalculate'),
    path('<int:pk>/core-significance/', views.task_core_significance, name='task_core_significance'),
    path('<int:pk>/edit/', views.task_edit, name='task_edit'),
    path('<int:pk>/export/', views.task_export, name='task_export'),
    path('<int:pk>/export/download/', views.task_export_download, name='task_export_download'),
    path('run/', views.run_optimization, name='run_optimization'),
]
