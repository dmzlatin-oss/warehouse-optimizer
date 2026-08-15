from django.urls import path
from . import views

app_name = 'nomenclature'

urlpatterns = [
    path('', views.sku_list, name='sku_list'),
    path('api/', views.sku_api, name='sku_api'),
    path('<int:pk>/', views.sku_detail, name='sku_detail'),
]
