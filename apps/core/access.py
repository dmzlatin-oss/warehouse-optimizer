"""Access control: who may see and work with which business division.

Single source of truth used by every app. Previously each app had its own
`_owns_task()` comparing a single `user.warehouse` to the task's warehouse,
which meant a user could only ever reach ONE warehouse - while a division such
as Екатеринбург has ten of them. Rights are now granted per division, and a
user may hold several.

Rules
-----
* superuser / staff  -> full access (unchanged behaviour for administrators);
* user with divisions -> access to tasks, standards and lists of those divisions
  (every warehouse of the division is covered);
* user with NO divisions -> no access to optimisation or standards at all.
  Access has to be granted deliberately by an administrator, so a newly created
  account cannot leak other people's numbers.
"""

from functools import wraps

from django.core.exceptions import PermissionDenied
from django.http import HttpResponseForbidden


def is_admin(user):
    """Administrators bypass division scoping entirely."""
    return bool(user and (user.is_superuser or user.is_staff))


def user_division_names(user):
    """Names of divisions granted to the user (empty tuple for admins/admins' peers)."""
    if not user or not user.is_authenticated:
        return ()
    if is_admin(user):
        return ()
    try:
        return tuple(user.divisions.values_list('name', flat=True))
    except (AttributeError, ValueError):
        # migrations not applied yet / DB without the table -> no access granted
        return ()


def has_division_access(user, division):
    """True when the user may work with the given division name.

    Admins always pass. Everyone else must have the division explicitly granted;
    an empty grant list means no access (fail closed).
    """
    if is_admin(user):
        return True
    if not division:
        return False
    return division in user_division_names(user)


def can_access_task(user, task):
    """Access check for an assortment task (division-based)."""
    if is_admin(user):
        return True
    if task is None:
        return False
    return has_division_access(user, getattr(task, 'division', None))


def allowed_divisions(user):
    """Division names the user may see; None means "no restriction" (admins)."""
    if is_admin(user):
        return None
    return user_division_names(user)


def filter_tasks(user, queryset, field='division'):
    """Restrict a task queryset to the user's divisions.

    Returns the queryset unchanged for admins; empty for a user with no grants,
    so a list page can never leak tasks from other divisions.
    """
    divisions = allowed_divisions(user)
    if divisions is None:
        return queryset
    if not divisions:
        return queryset.none()
    return queryset.filter(**{f'{field}__in': divisions})


def forbidden_response():
    """403 body used where a bare JsonResponse/HTTP response is expected."""
    return HttpResponseForbidden(
        'Недостаточно прав: подразделение не назначено этому пользователю.')


def division_required(view):
    """Decorator for views that must refuse users without any division grant."""
    @wraps(view)
    def _wrapped(request, *args, **kwargs):
        if not is_admin(request.user) and not user_division_names(request.user):
            return forbidden_response()
        return view(request, *args, **kwargs)
    return _wrapped


def require_division_task(request, task):
    """Raise PermissionDenied unless the user may touch this task.

    Use inside a view that already loaded the task, for a single place that
    both HTML and JSON paths go through.
    """
    if not can_access_task(request.user, task):
        raise PermissionDenied(
            'Недостаточно прав: задача относится к другому подразделению.')