import os
os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings.development'
import django
django.setup()
print("Session learnings to save:")
print("- Assortment filters: ALL_FILTERS in task_detail.html, dynamic filter picker with checkboxes")
print("- Standards calculation needs same filter mechanism + persistent storage")
print("- Correction filter uses F() comparison: selected != auto_selected")
print("- ABC calculation per product group, thresholds from SystemSetting")
print("- Coverage calculated per order (all SKUs selected), not per SKU")
