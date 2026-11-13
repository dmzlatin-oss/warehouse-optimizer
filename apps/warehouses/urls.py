from django.urls import path
from . import views

app_name = 'warehouses'

urlpatterns = [
    path('', views.warehouse_list, name='warehouse_list'),
    path('api/', views.warehouse_api, name='warehouse_api'),
    path('<int:pk>/', views.warehouse_detail, name='warehouse_detail'),
    path('<int:pk>/head/', views.warehouse_update_head, name='warehouse_update_head'),
    path('create/', views.warehouse_create, name='warehouse_create'),
]
