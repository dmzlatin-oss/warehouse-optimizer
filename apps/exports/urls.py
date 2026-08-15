from django.urls import path
from . import views

app_name = 'exports'

urlpatterns = [
    path('', views.export_list, name='export_list'),
    path('generate/', views.generate_export, name='generate_export'),
    path('download/<int:pk>/', views.download_export, name='download_export'),
]
