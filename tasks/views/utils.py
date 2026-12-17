# Not endpoints — internal helpers reused everywhere. These should be imported by every other file, so they belong in a shared module.

def _is_admin(request):
    # request.user is a SimplePrincipal wrapping either Admin or Employee
    # (see accounts/authentication.py) — .role is "admin" or "employee".
    return getattr(request.user, "role", None) == "admin"


def _current_employee(request):
    """Returns the logged-in Employee, or None if the caller isn't an employee."""
    if getattr(request.user, "role", None) != "employee":
        return None
    return request.user.instance

def _current_admin(request):
    if getattr(request.user, "role", None) != "admin":
        return None
    return request.user.instance

def _current_task_actor(request):
    """('employee', instance) or ('admin', instance) or (None, None) — whoever's logged in."""
    employee = _current_employee(request)
    if employee is not None:
        return "employee", employee
    admin = _current_admin(request)
    if admin is not None:
        return "admin", admin
    return None, None

def _is_task_assignee(request, task):
    """True if the logged-in principal is who this task is actually assigned to."""
    kind, actor = _current_task_actor(request)
    if kind == "employee":
        return task.assigned_to_id == actor.id or task.assignments.filter(employee_id=actor.id).exists()
    if kind == "admin":
        return task.assigned_to_admin_id == actor.id or task.assignments.filter(admin_id=actor.id).exists()
    return False

def _is_tl(request):
    employee = _current_employee(request)
    return bool(employee and employee.is_active and employee.role.strip().lower() in {"tl", "team lead"})

def _can_manage_tasks(request):
    """Admin-only."""
    return _is_admin(request)

def _owns_task_for_management(request, task):
    """Admin-only."""
    return _is_admin(request)

def _can_review_task(request, task, assignment=None):
    """Admins can review all tasks; TLs can review tasks assigned to direct reports."""
    if _is_admin(request):
        return True
    employee = _current_employee(request)
    from django.db.models import Q
    if task.inter_team_workflow_id and employee:
        workflow = task.inter_team_workflow
        if workflow.created_by_employee_id == employee.id:
            return True
        if task.assigned_by_employee_id == employee.id:
            return True
        if assignment is not None:
            return bool(
                _is_tl(request)
                and assignment.employee_id
                and assignment.employee.is_active
                and (
                    assignment.employee.belong_to_tl_id == employee.id
                    or (assignment.employee.department or "").strip().casefold()
                    == (employee.department or "").strip().casefold()
                )
            )
        if _is_tl(request) and task.assigned_to_id and task.assigned_to.belong_to_tl_id == employee.id:
            return True
    if not employee or not _is_tl(request):
        return False
    if task.assigned_by_employee_id == employee.id:
        return True
    if assignment is not None:
        return bool(
            assignment.employee_id
            and assignment.employee.is_active
            and (
                assignment.employee.belong_to_tl_id == employee.id
                or (assignment.employee.department or "").strip().casefold()
                == (employee.department or "").strip().casefold()
            )
        )
    return bool(
        (task.assigned_to_id and (
            task.assigned_to.belong_to_tl_id == employee.id
            or (task.assigned_to.department or "").strip().casefold()
            == (employee.department or "").strip().casefold()
        ))
        or task.assignments.filter(
            employee__is_active=True,
        ).filter(
            Q(employee__belong_to_tl=employee)
            | Q(employee__department__iexact=employee.department)
        ).exists()
    )


def timezone_now():
    from django.utils import timezone
    return timezone.now()


def _employee_is_checked_in(request):
    """Whether the authenticated employee has an active punch for today."""
    from attendance.models import Attendance
    from django.utils import timezone

    employee = _current_employee(request)
    if employee is None:
        return False
    return Attendance.objects.filter(
        employee=employee,
        date=timezone.localdate(),
        in_time__isnull=False,
        out_time__isnull=True,
    ).exists()

# tasks/views/utils.py — add this

def task_list_queryset():
    """
    Base queryset for every view that returns TaskListSerializer output.
    Kills the N+1s that TaskListSerializer's SerializerMethodFields cause:
    assignee_name/role, department_name, assigned_by_name, has_active_session,
    attachments — each would otherwise be a separate query per row.
    """
    from django.db.models import Exists, OuterRef
    from ..models import Task, TimerSession

    return (
        Task.objects
        .select_related(
            "assigned_to", "assigned_to__belong_to_tl", "assigned_to_admin",
            "assigned_by_admin", "assigned_by_employee", "reviewed_by_admin", "reviewed_by_employee",
            "department_request_decided_by", "inter_team_workflow",
        )
        .prefetch_related("attachments")
        .prefetch_related("assignments__employee", "assignments__admin")
        .annotate(
            _has_active_session=Exists(
                TimerSession.objects.filter(task=OuterRef("pk"), end_time__isnull=True)
            )
        )
    )
    
from django.http import JsonResponse
from ..models import Task

def health_check(request):
    Task.objects.exists()   # tiny DB query — keeps Supabase awake too
    return JsonResponse({"status": "ok"})
