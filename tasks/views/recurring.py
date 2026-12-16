# tasks/recurring.py
import datetime
from datetime import timedelta
from django.db.models import Max, Q
from django.utils import timezone
from tasks.models import Task, TaskAssignment, RecurringTaskDefinition
from ..serializers import TaskListSerializer, serialize_assignment_task, RecurringTaskDefinitionSerializer, RecurringTaskDefinitionCreateSerializer
from .utils import _is_admin, _current_employee, _is_tl, _can_manage_tasks, task_list_queryset, _employee_is_checked_in
from tasks.notification_utils import notify_department_request_created

from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework import status
from django.shortcuts import get_object_or_404

def generate_recurring_tasks(as_of_date=None):
    as_of_date = as_of_date or timezone.localdate()

    # Earlier versions pre-created one upcoming occurrence. Remove untouched
    # future placeholders so the task only enters the database on its scheduled
    # day. Preserve any future row that already has recorded work.
    Task.objects.filter(
        recurring_source__isnull=False,
        generated_for_date__gt=as_of_date,
        task_status=Task.Status.NOT_STARTED,
        total_time_taken=0,
        submitted_date__isnull=True,
        sessions__isnull=True,
    ).delete()

    defs = RecurringTaskDefinition.objects.filter(
        is_active=True,
    ).filter(Q(end_date__isnull=True) | Q(end_date__gte=as_of_date))

    for d in defs:
        # Only create occurrences whose scheduled date has arrived. Future
        # occurrences must not appear in the task list before their due day.
        last_generated = d.generated_tasks.filter(
            generated_for_date__lte=as_of_date
        ).aggregate(m=Max("generated_for_date"))["m"]
        cursor = (last_generated + timedelta(days=1)) if last_generated else d.start_date
        walk_until = min(as_of_date, d.end_date) if d.end_date else as_of_date
        
        # Set of dates excluded by Admin / TL
        excluded = set(d.excluded_dates or [])

        while cursor <= walk_until:
            cursor_str = cursor.isoformat()
            if cursor.weekday() in d.weekdays and cursor_str not in excluded:
                occurrence, was_created = Task.objects.get_or_create(
                    recurring_source=d,
                    generated_for_date=cursor,
                    defaults=dict(
                        project_name=d.project_name, 
                        department=d.department,
                        task_name=d.task_name,
                        task_details=d.task_details,
                        assigned_to=d.assigned_to,
                        assigned_to_admin=d.assigned_to_admin,   # NEW — carry the admin FK through too
                        priority=d.priority,
                        allotted_time=d.allotted_time,
                        due_date=cursor,
                        assigned_by_admin=d.assigned_by_admin,
                        assigned_by_employee=d.assigned_by_employee,
                        created_by_admin=d.created_by_admin,
                        created_by_employee=d.created_by_employee,
                        department_request_status=(
                            Task.DepartmentRequestStatus.PENDING
                            if d.created_by_employee_id
                            and d.assigned_to_id
                            and (d.created_by_employee.department or "").strip().casefold() != (d.department or "").strip().casefold()
                            else Task.DepartmentRequestStatus.NOT_REQUESTED
                        ),
                        task_status=Task.Status.NOT_STARTED,
                    ),
                )
                if was_created:
                    notify_department_request_created(occurrence)
            cursor += timedelta(days=1)

@api_view(["POST"])
@permission_classes([IsAuthenticated])
def toggle_recurring_date(request, pk):
    """
    POST /api/tasks/recurring/<pk>/toggle_date/
    Payload: { "date": "YYYY-MM-DD" }
    Toggles a specific date between excluded (skipped) and included.
    If unticked (excluded), removes any unstarted task that was already generated for that day.
    """
    definition = get_object_or_404(RecurringTaskDefinition, pk=pk)
    if not _owns_recurring_for_management(request, definition):
        return Response({"detail": "You do not have permission to edit this schedule."}, status=status.HTTP_403_FORBIDDEN)
    target_date = request.data.get("date")
    if not target_date:
        return Response({"detail": "Date is required (YYYY-MM-DD)."}, status=status.HTTP_400_BAD_REQUEST)
    excluded = list(definition.excluded_dates or [])
    if target_date in excluded:
        # Untick -> Re-tick (Include again)
        excluded.remove(target_date)
        definition.excluded_dates = excluded
        definition.save(update_fields=["excluded_dates"])
        generate_recurring_tasks()
        action_taken = "included"
    else:
        # Tick -> Untick (Exclude / Skip this date)
        excluded.append(target_date)
        definition.excluded_dates = excluded
        definition.save(update_fields=["excluded_dates"])
        # Delete / clear any unstarted task generated for that date
        try:
            parsed_date = datetime.date.fromisoformat(target_date)
            Task.objects.filter(
                recurring_source=definition,
                generated_for_date=parsed_date,
                task_status=Task.Status.NOT_STARTED,
            ).delete()
        except Exception:
            pass
        action_taken = "excluded"
    return Response({
        "status": "success",
        "action": action_taken,
        "date": target_date,
        "definition": RecurringTaskDefinitionSerializer(definition, context={"request": request}).data,
    })
    
# ── Recurring task definition views ────────────────────────────────────────
# Create/list/stop recurring task definitions.

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_recurring_tasks(request):
    """GET /api/tasks/recurring/ — admin-only, sitewide management list."""
    department = request.query_params.get("department", "").strip()
    project_name = request.query_params.get("project_name", "").strip()
    scope = request.query_params.get("scope", "mine").strip().lower()
    defs = RecurringTaskDefinition.objects.all()
    if not _is_admin(request):
        employee = _current_employee(request)
        if not employee:
            return Response([], status=status.HTTP_200_OK)
        if scope == "team":
            if not _is_tl(request):
                return Response({"detail": "Team Lead access is required."}, status=status.HTTP_403_FORBIDDEN)
            defs = defs.filter(
                Q(assigned_to=employee)
                | Q(assigned_to__belong_to_tl=employee, assigned_to__is_active=True)
                | Q(created_by_employee=employee)
            )
        elif scope in {"department", "department_mine"}:
            if not _is_tl(request) or not department:
                return Response({"detail": "Team Lead access and a department are required."}, status=status.HTTP_403_FORBIDDEN)
            defs = defs.filter(department__iexact=department)
        else:
            defs = defs.filter(Q(assigned_to=employee) | Q(created_by_employee=employee))
    if department and (_is_admin(request) or scope != "mine"):
        defs = defs.filter(department__iexact=department)
    if project_name:
        defs = defs.filter(project_name=project_name)
    return Response(RecurringTaskDefinitionSerializer(defs, many=True, context={"request": request}).data)


@api_view(["GET", "PATCH"])
@permission_classes([IsAuthenticated])
def recurring_task_detail(request, pk):
    """Read or update a recurring schedule and reconcile pending occurrences."""
    definition = get_object_or_404(RecurringTaskDefinition, pk=pk)
    if request.method == "GET":
        if not _is_admin(request):
            employee = _current_employee(request)
            if not employee or (
                definition.assigned_to_id != employee.id
                and definition.created_by_employee_id != employee.id
                and definition.assigned_by_employee_id != employee.id
                and not (
                    _is_tl(employee)
                    and (definition.department or "").strip().lower()
                    == (employee.department or "").strip().lower()
                )
            ):
                return Response({"detail": "Not authorized."}, status=status.HTTP_403_FORBIDDEN)
        return Response(RecurringTaskDefinitionSerializer(definition, context={"request": request}).data)

    if not _owns_recurring_for_management(request, definition):
        return Response({"detail": "Only the schedule creator can edit it."}, status=status.HTTP_403_FORBIDDEN)

    serializer = RecurringTaskDefinitionCreateSerializer(definition, data=request.data, partial=True)
    serializer.is_valid(raise_exception=True)
    definition = serializer.save()

    today = timezone.localdate()
    pending = definition.generated_tasks.filter(
        task_status=Task.Status.NOT_STARTED,
        generated_for_date__gte=today,
    )
    allowed_weekdays = set(definition.weekdays or [])
    excluded = set(definition.excluded_dates or [])
    for task in pending:
        occurrence_date = task.generated_for_date
        if (
            occurrence_date < definition.start_date
            or (definition.end_date and occurrence_date > definition.end_date)
            or occurrence_date.weekday() not in allowed_weekdays
            or occurrence_date.isoformat() in excluded
        ):
            task.delete()
            continue
        task.project_name = definition.project_name
        task.department = definition.department
        task.task_name = definition.task_name
        task.task_details = definition.task_details
        task.assigned_to = definition.assigned_to
        task.assigned_to_admin = definition.assigned_to_admin
        task.priority = definition.priority
        task.allotted_time = definition.allotted_time
        task.save(update_fields=[
            "project_name", "department", "task_name", "task_details", "assigned_to",
            "assigned_to_admin", "priority", "allotted_time",
        ])

    generate_recurring_tasks()
    return Response(RecurringTaskDefinitionSerializer(definition, context={"request": request}).data)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_my_recurring_tasks(request):
    """Deprecated: TL concept removed."""
    return Response([])


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def create_recurring_task(request):
    employee = None if _is_admin(request) else _current_employee(request)
    if not _is_admin(request) and employee is None:
        return Response({"detail": "Only admins and employees can create recurring tasks."}, status=status.HTTP_403_FORBIDDEN)
    if employee is not None and not _employee_is_checked_in(request):
        return Response({"detail": "Check in before creating a recurring task."}, status=status.HTTP_403_FORBIDDEN)

    serializer = RecurringTaskDefinitionCreateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)

    workspace_scope = str(request.data.get("workspace_scope") or "mine").strip().lower()
    if workspace_scope in {"department", "department_mine"} and not _is_tl(request):
        return Response({"detail": "Only team leads can create recurring tasks on another department board."}, status=status.HTTP_403_FORBIDDEN)

    if _is_tl(request):
        assignee = serializer.validated_data.get("assigned_to")
        department = str(serializer.validated_data.get("department") or "").strip()
        if workspace_scope in {"department", "department_mine"}:
            if not department:
                return Response({"detail": "Choose a destination department."}, status=status.HTTP_400_BAD_REQUEST)
            if assignee is not None and (not assignee.is_active or assignee.department.casefold() != department.casefold()):
                return Response({"detail": "Choose an active employee from the destination department."}, status=status.HTTP_403_FORBIDDEN)
        elif assignee is not None and (
            not assignee.is_active
            or (assignee.id != employee.id and assignee.belong_to_tl_id != employee.id)
        ):
            return Response(
                {"detail": "You can assign recurring tasks to yourself or your active direct reports."},
                status=status.HTTP_403_FORBIDDEN,
            )

    from accounts.models import Admin, Employee

    reporter_type = request.data.get("reporter_type")
    reporter_id = request.data.get("reporter_id")
    reporter_key = str(request.data.get("reporter") or "").strip()
    if reporter_key and not reporter_type:
        if reporter_key.startswith("admin_"):
            reporter_type, reporter_id = "admin", reporter_key.removeprefix("admin_")
        elif reporter_key.startswith(("tl_", "emp_")):
            reporter_type, reporter_id = "employee", reporter_key.split("_", 1)[1]

    reporter_admin = None
    reporter_employee = None
    if reporter_type == "admin" and reporter_id:
        reporter_admin = Admin.objects.filter(pk=reporter_id, is_active=True).first()
        if reporter_admin is None:
            return Response({"detail": "Select a valid reporter."}, status=status.HTTP_400_BAD_REQUEST)
    elif reporter_type in ("tl", "employee") and reporter_id:
        reporter_employee = Employee.objects.filter(pk=reporter_id, is_active=True).first()
        if reporter_employee is None:
            return Response({"detail": "Select a valid reporter."}, status=status.HTTP_400_BAD_REQUEST)
    elif reporter_key:
        return Response({"detail": "Select a valid reporter."}, status=status.HTTP_400_BAD_REQUEST)

    definition = serializer.save(
        assigned_by_admin=reporter_admin,
        assigned_by_employee=reporter_employee,
        created_by_admin=request.user.instance if _is_admin(request) else None,
        created_by_employee=employee,
    )
    generate_recurring_tasks()

    assignee = definition.assigned_to or definition.assigned_to_admin
    if assignee:
        next_task = definition.generated_tasks.order_by("generated_for_date", "id").first()
        if next_task:
            sender = request.user.instance.name if hasattr(request.user, "instance") and request.user.instance else "Management"
            from ..models import Notification
            from ..notification_utils import send_notification, task_notification_url
            send_notification(
                recipient=assignee,
                title="New Recurring Task Assigned",
                message=f"{sender} assigned you a recurring task: '{definition.task_name}'.",
                event_type=Notification.EventType.TASK_ASSIGNED,
                action_url=task_notification_url(next_task, assignee),
                sender_name=sender,
            )

    return Response(RecurringTaskDefinitionSerializer(definition, context={"request": request}).data, status=status.HTTP_201_CREATED)

def _owns_recurring_for_management(request, definition):
    """Only the creator may change a recurring schedule."""
    actor = getattr(request.user, "instance", None)
    if actor is None:
        return False
    if _is_admin(request):
        return definition.created_by_admin_id == actor.id
    return definition.created_by_employee_id == actor.id


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def stop_recurring_task(request, pk):
    """
    POST /api/tasks/recurring/<id>/stop/
    Only the rule creator can stop it.
    """
    definition = get_object_or_404(RecurringTaskDefinition, pk=pk)
    if not _owns_recurring_for_management(request, definition):
        return Response({"detail": "Only the schedule creator can stop it."}, status=status.HTTP_403_FORBIDDEN)

    definition.is_active = False
    definition.save(update_fields=["is_active"])
    return Response(RecurringTaskDefinitionSerializer(definition, context={"request": request}).data)


# ── Lazy-fallback hooks for the listing views ───────────────────────────────
# tasks/views/task_crud.py — same file as get_all_tasks / get_my_tasks / get_tl_tasks

# tasks/views/recurring.py
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_all_tasks(request):
    generate_recurring_tasks()
    tasks = task_list_queryset()
    if _is_admin(request):
        tasks = tasks.order_by("-assigned_date", "-id")
    else:
        employee = _current_employee(request)
        if employee is None:
            return Response([], status=status.HTTP_200_OK)
        from django.db.models import F
        tasks = tasks.filter(assigned_to=employee).order_by(
            F("due_date").asc(nulls_last=True), F("due_time").asc(nulls_last=True), "id"
        )
    return Response(TaskListSerializer(tasks, many=True).data)

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_my_tasks(request):
    generate_recurring_tasks()
    employee = _current_employee(request)
    if employee is None:
        return Response({"detail": "Employees only."}, status=status.HTTP_403_FORBIDDEN)
    
    mode = request.query_params.get("mode", "").strip().lower()
    bucket = request.query_params.get("bucket", "all").strip().lower()
    notification_task_id = request.query_params.get("task_id", "")
    notification_task_q = Q(pk=int(notification_task_id)) if notification_task_id.isdigit() else Q(pk__isnull=True)
    from django.db.models import F
    tasks = task_list_queryset().filter(assigned_to=employee).order_by(
        F("due_date").asc(nulls_last=True), F("due_time").asc(nulls_last=True), "id"
    )
    if mode == "normal":
        tasks = tasks.filter(recurring_source__isnull=True, inter_team_workflow__isnull=True)
    elif mode == "recurring":
        tasks = tasks.filter(recurring_source__isnull=False, inter_team_workflow__isnull=True)
    elif mode != "interteam":
        tasks = tasks.filter(inter_team_workflow__isnull=True)

    external_task_q = Q(
        department_request_status__in=[
            Task.DepartmentRequestStatus.PENDING,
            Task.DepartmentRequestStatus.APPROVED,
        ],
        created_by_employee__isnull=False,
    ) & ~Q(created_by_employee__department__iexact=F("department"))
    if bucket == "active":
        tasks = tasks.filter(~Q(task_status__in=[
            Task.Status.SUBMITTED,
            Task.Status.RESUBMITTED,
            Task.Status.COMPLETED,
            Task.Status.CANCELLED,
        ]) | notification_task_q)
    elif bucket == "submitted":
        tasks = tasks.filter(Q(task_status__in=[Task.Status.SUBMITTED, Task.Status.RESUBMITTED]) | notification_task_q)
    elif bucket == "completed":
        tasks = tasks.filter(Q(task_status=Task.Status.COMPLETED) | notification_task_q)
    elif bucket == "external":
        tasks = tasks.filter(external_task_q)

    if mode == "interteam":
        tasks = tasks.filter(inter_team_is_active=True)

    if bucket != "external":
        tasks = tasks.exclude(department_request_status=Task.DepartmentRequestStatus.PENDING)
        tasks = tasks.exclude(external_task_q)

    result = TaskListSerializer(tasks, many=True).data

    # Shared normal tasks keep one Task row; expose one employee-specific row
    # for each matching TaskAssignment so each assignee sees their own hours
    # and workflow status in their personal workspace.
    if mode != "recurring":
        assignments = TaskAssignment.objects.filter(
            employee=employee,
            task__recurring_source__isnull=True,
        ).select_related("task").order_by(
            "task__due_date", "task__due_time", "task_id"
        )
        if bucket == "active":
            assignments = assignments.filter(status__in=[
                TaskAssignment.Status.NOT_STARTED,
                TaskAssignment.Status.IN_PROGRESS,
                TaskAssignment.Status.PAUSED,
                TaskAssignment.Status.REWORK_NEEDED,
            ])
        elif bucket == "submitted":
            assignments = assignments.filter(status__in=[TaskAssignment.Status.SUBMITTED, TaskAssignment.Status.RESUBMITTED])
        elif bucket == "completed":
            assignments = assignments.filter(status=TaskAssignment.Status.COMPLETED)
        elif bucket == "external":
            assignments = assignments.none()

        if bucket != "external":
            assignments = assignments.exclude(task__department_request_status=Task.DepartmentRequestStatus.PENDING)

        for assignment in assignments:
            result.append(serialize_assignment_task(assignment))

    result.sort(key=lambda row: (row.get("due_date") or "9999-12-31", row.get("due_time") or "23:59:59", row.get("id") or 0))
    return Response(result)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_tl_tasks(request):
    """Return tasks assigned to the authenticated Team Lead's direct reports."""
    if not _is_tl(request):
        return Response({"detail": "Team Leads only."}, status=status.HTTP_403_FORBIDDEN)

    generate_recurring_tasks()
    employee = _current_employee(request)
    report_ids = employee.team_members.filter(is_active=True).values_list("id", flat=True)
    tasks = task_list_queryset().filter(assigned_to_id__in=report_ids).order_by("-assigned_date", "-id")
    return Response(TaskListSerializer(tasks, many=True).data)

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_assigned_recurring_tasks(request):
    """
    GET /api/tasks/recurring/assigned_to_me/
    Returns active scheduled task rules assigned to the currently logged in user (Admin or Employee).
    """
    generate_recurring_tasks()
    if _is_admin(request):
        defs = RecurringTaskDefinition.objects.filter(
            assigned_to_admin=request.user.instance, is_active=True
        )
    else:
        employee = _current_employee(request)
        if not employee:
            return Response([], status=status.HTTP_200_OK)
        defs = RecurringTaskDefinition.objects.filter(
            assigned_to=employee, is_active=True
        )
    return Response(RecurringTaskDefinitionSerializer(defs, many=True).data)
