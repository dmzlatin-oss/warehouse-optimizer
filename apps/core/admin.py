from django import forms
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.contrib.auth.forms import UserChangeForm

from .models import User, SystemSetting, CalculationRun, ProductionCalendar
from apps.warehouses.models import Division, Warehouse


class UserAdminForm(UserChangeForm):
    """User form with the granted divisions rendered as a checkbox list.

    Django's default many-to-many widget is a multi-select box: with dozens of
    divisions you cannot see which ones are ticked, and Ctrl-click is easy to
    get wrong. Checkboxes make the grant reviewable at a glance, which matters
    because this field decides whose numbers the user can see.
    """

    class Meta:
        model = User
        fields = '__all__'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if 'warehouse' in self.fields:
            self.fields['warehouse'].queryset = Warehouse.objects.select_related(
                'division_ref').order_by('division', 'name')
            self.fields['warehouse'].required = False


@admin.register(Division)
class DivisionAdmin(admin.ModelAdmin):
    list_display = ['name', 'is_active', 'warehouse_count', 'user_count']
    list_filter = ['is_active']
    search_fields = ['name', 'description']
    ordering = ['name']

    @admin.display(description='Складов')
    def warehouse_count(self, obj):
        return obj.warehouses.count()

    @admin.display(description='Пользователей')
    def user_count(self, obj):
        return obj.users.count()


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    form = UserAdminForm
    list_display = ['username', 'email', 'first_name', 'last_name',
                    'is_active', 'is_staff', 'is_superuser',
                    'get_divisions', 'warehouse']
    list_filter = ['is_active', 'is_staff', 'is_superuser', 'divisions']
    search_fields = ['username', 'email', 'first_name', 'last_name']
    # 'divisions' is deliberately NOT in filter_horizontal: that widget would
    # override the checkbox list built in UserAdminForm, and with 41 divisions a
    # multi-select box is unusable.
    filter_horizontal = ['groups', 'user_permissions']

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        # Route every M2M field through here, then override just `divisions`.
        # Assigning the widget in the form's __init__ is too late: Django's
        # UserAdmin replaces the widget after the form is constructed, which is
        # why the "add user" page fell back to a multi-select box.
        field = super().formfield_for_manytomany(db_field, request, **kwargs)
        if db_field.name == 'divisions':
            field.widget = forms.CheckboxSelectMultiple(
                choices=[(d.name, d.name) for d in Division.objects.filter(is_active=True)],
            )
            field.help_text = (
                'Какие подразделения доступны сотруднику. Пусто = не видит '
                'ни оптимизацию, ни нормативы. Сотрудник получает все склады '
                'выбранных подразделений.')
        return field

    @admin.display(description='Подразделения')
    def get_divisions(self, obj):
        names = [d.name for d in obj.divisions.all()]
        if not names:
            return '— нет доступа —'
        return ', '.join(names)

    fieldsets = DjangoUserAdmin.fieldsets + (
        ('Доступ по подразделениям', {
            'fields': ('divisions',),
            'description': (
                'Сотрудник видит задачи, нормативы и списки только по выбранным '
                'подразделениям (все склады этих подразделений). '
                'Пустой список = нет доступа.'
            ),
        }),
    )
    # Django's UserAdmin keeps its own add_fieldsets, so the new field has to be
    # added there explicitly or it would only appear on the "change" form.
    add_fieldsets = DjangoUserAdmin.add_fieldsets
    _add_own_fields = list(add_fieldsets[0][1]['fields']) + ['divisions']
    add_fieldsets = ((add_fieldsets[0][0], {'fields': _add_own_fields}),) + add_fieldsets[1:]


admin.site.register(SystemSetting)
admin.site.register(CalculationRun)
admin.site.register(ProductionCalendar)