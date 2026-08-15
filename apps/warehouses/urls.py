from django.urls import path
from . import views

app_name = 'warehouses'

urlpatterns = [
    path('', views.warehouse_list, name='warehouse_list'),
    path('api/', views.warehouse_api, name='warehouse_api'),
    path('<int:pk>/', views.warehouse_detail, name='warehouse_detail'),
    path('create/', views.warehouse_create, name='warehouse_create'),
]
