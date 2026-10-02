import os, sys, django
sys.path.insert(0, r"E:/Docker_files/docs/Warehouse optimization (mimo)/warehouse_optimizer")
os.environ.setdefault("DJANGO_SETTINGS_MODULE","config.settings.development")
django.setup()
from django.contrib import admin
UA = admin.site._registry[__import__("apps.core.models",fromlist=["User"]).User]
print("ADD fieldsets   :", UA.add_fieldsets)
print()
print("CHANGE fieldsets:", [ (n, list(fs.get("fields",[]))) for n,fs in UA.fieldsets ])
