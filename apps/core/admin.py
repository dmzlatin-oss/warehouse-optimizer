from django.contrib import admin
from .models import User, SystemSetting, CalculationRun, ProductionCalendar

admin.site.register(User)
admin.site.register(SystemSetting)
admin.site.register(CalculationRun)
admin.site.register(ProductionCalendar)
