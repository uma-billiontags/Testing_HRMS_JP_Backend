# Task CRUD & Listing
# Core task creation, assignment, and listing across roles.

from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes, parser_classes
from rest_framework.parsers import MultiPartParser, FormParser
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from accounts.models import Employee, Admin
from ..models import Task, TaskAssignment, TaskAttachment, Notification, TaskProject
from ..serializers import (
    TaskListSerializer, TaskCreateSerializer, TaskAssignSerializer,
    TaskCreateAssignSerializer,
    TaskAttachmentSerializer, serialize_assignment_task
)
from ..activity import ActivityLog, log_activity
from ..notification_utils import (
    send_notification, task_notification_url, department_task_notification_url,
    notify_department_request_created,
)
from django.db import transaction
from django.utils import timezone
import math
from .utils import (
    _is_admin, _current_employee, _is_tl, _can_manage_tasks,
    _owns_task_for_management, task_list_queryset, _current_task_actor, _is_task_assignee,
    _employee_is_checked_in,
)


def parse_due_time(time_str):
    if not time_str:
        return None
    import datetime
    if isinstance(time_str, datetime.time):
        return time_str
    time_str = str(time_str).strip()
    for fmt in ("%H:%M:%S", "%H:%M", "%I:%M %p", "%I:%M%p", "%I:%M:%S %p", "%I:%M:%S%p"):
        try:
            return datetime.datetime.strptime(time_str, fmt).time()
        except ValueError:
            pass
    return None


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def create_task(request):
    if not _is_admin(request):
        return Response({"detail": "Only admins can create tasks."}, status=status.HTTP_403_FORBIDDEN)
    serializer = TaskCreateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)

    task = serializer.save(created_by_admin=request.user.instance)
    return Response(TaskListSerializer(task).data, status=status.HTTP_201_CREATED)


@api_view(["PATCH"])
@permission_classes([IsAuthenticated])
def assign_task(request, pk):
    task = get_object_or_404(Task, pk=pk)
    if task.task_status == Task.Status.COMPLETED:
        return Response({"detail": "Completed tasks are locked and cannot be edited."}, status=status.HTTP_409_CONFLICT)
    if not _is_admin(request):
        return Response({"detail": "Only admins can assign tasks."}, status=status.HTTP_403_FORBIDDEN)

    serializer = TaskAssignSerializer(task, data=request.data, partial=True)
    serializer.is_valid(raise_exception=True)

    new_employee = serializer.validated_data.get("assigned_to")
    new_admin = serializer.validated_data.get("assigned_to_admin")

    # Check if the assignee was actually changed to someone else
    assignee_changed = (
        ("assigned_to" in serializer.validated_data and new_employee != task.assigned_to) or
        ("assigned_to_admin" in serializer.validated_data and new_admin != task.assigned_to_admin)
    )

    with transaction.atomic():
        if assignee_changed:
            # If reassigned to a different person, close any running timer first
            open_session = task.sessions.filter(end_time__isnull=True).first()
            if open_session:
                open_session.close()
                task.recalc_total_time()
            task = serializer.save(task_status=Task.Status.NOT_STARTED)

            sender = request.user.instance.name if hasattr(request.user, "instance") and request.user.instance else "Management"
            assignee = task.assigned_to if task.assigned_to else task.assigned_to_admin
            url = task_notification_url(task, assignee)
            send_notification(
                recipient=assignee,
                title="Task Reassigned to You",
                message=f"{sender} assigned you task: '{task.task_name}' (Priority: {task.priority.capitalize()}).",
                event_type=Notification.EventType.TASK_ASSIGNED,
                action_url=url,
                sender_name=sender,
            )
        else:
            # If only details (due date, priority, hours) changed, PRESERVE current task_status
            task = serializer.save()

    return Response(TaskListSerializer(task).data)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def create_and_assign_task(request):
    if not _is_admin(request):
        return Response({"detail": "Only admins can create tasks."}, status=status.HTTP_403_FORBIDDEN)
    serializer = TaskCreateAssignSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)

    with transaction.atomic():
        task = serializer.save(
            created_by_admin=request.user.instance,
            task_status=Task.Status.NOT_STARTED,
        )

        log_activity(
            task, request.user, ActivityLog.Action.CREATED,
            to_status="not_started",
            details={
                "assigned_to": task.assignee_name,
                "assignee_role": task.assignee_role,
                "priority": task.priority,
                "due_date": str(task.due_date) if task.due_date else None,
                "allotted_time": str(task.allotted_time) if task.allotted_time is not None else None,
            },
        )

        sender = request.user.instance.name if hasattr(request.user, "instance") and request.user.instance else "Management"
        assignee = task.assigned_to if task.assigned_to else task.assigned_to_admin
        url = task_notification_url(task, assignee)
        send_notification(
            recipient=assignee,
            title="New Task Assigned",
            message=f"{sender} assigned you a new task: '{task.task_name}' (Priority: {task.priority.capitalize()}).",
            event_type=Notification.EventType.TASK_ASSIGNED,
            action_url=url,
            sender_name=sender,
        )

    return Response(TaskListSerializer(task).data, status=status.HTTP_201_CREATED)

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_all_departments(request):
    """GET /api/tasks/get_all_departments/"""
    from accounts.views import _get_all_active_departments
    all_depts = _get_all_active_departments()
    return Response([{"id": name, "name": name} for name in all_depts])


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_departments_overview(request):
    """
    GET /api/tasks/departments/overview/
    Returns all departments with statistics for Trello-style cards.
    """
    from ..models import get_department_prefix
    from accounts.views import _get_all_active_departments
    if not (_is_admin(request) or _is_tl(request)):
        return Response({"detail": "Team Lead access is required."}, status=status.HTTP_403_FORBIDDEN)
    all_depts = _get_all_active_departments()

    data = []
    for dept in all_depts:
        employees_qs = Employee.objects.filter(department=dept, is_active=True)
        tl_names = list(
            employees_qs.filter(role__iregex=r"^(tl|team lead)$")
            .order_by("name")
            .values_list("name", flat=True)
        )
        tasks_qs = Task.objects.filter(department=dept)
        total_tasks = tasks_qs.count()

        projects = list(
            tasks_qs.exclude(project_name="")
            .values_list("project_name", flat=True)
            .distinct()
            .order_by("project_name")
        )
        completed = tasks_qs.filter(task_status=Task.Status.COMPLETED).count()
        review = tasks_qs.filter(task_status__in=[Task.Status.SUBMITTED, Task.Status.RESUBMITTED]).count()
        rework = tasks_qs.filter(task_status=Task.Status.REWORK_NEEDED).count()
        open_count = tasks_qs.filter(task_status__in=[
            Task.Status.NOT_STARTED,
            Task.Status.IN_PROGRESS,
            Task.Status.PAUSED,
            Task.Status.ON_HOLD,
            Task.Status.SUBMITTED,
            Task.Status.RESUBMITTED
        ]).count()

        completion_rate = round((completed / total_tasks * 100), 1) if total_tasks > 0 else 0

        # Normal tasks vs Recurring tasks breakdown
        normal_qs = tasks_qs.filter(recurring_source__isnull=True)
        recurring_qs = tasks_qs.filter(recurring_source__isnull=False)

        normal_projects = list(normal_qs.exclude(project_name="").values_list("project_name", flat=True).distinct())
        recurring_projects = list(recurring_qs.exclude(project_name="").values_list("project_name", flat=True).distinct())

        normal_completed = normal_qs.filter(task_status=Task.Status.COMPLETED).count()
        normal_total = normal_qs.count()
        normal_completion_rate = round((normal_completed / normal_total * 100), 1) if normal_total > 0 else 0

        rec_completed = recurring_qs.filter(task_status=Task.Status.COMPLETED).count()
        rec_total = recurring_qs.count()
        rec_completion_rate = round((rec_completed / rec_total * 100), 1) if rec_total > 0 else 0

        data.append({
            "name": dept,
            "prefix": get_department_prefix(dept),
            "members_count": employees_qs.count(),
            "team_leads": tl_names,
            "projects_count": len(projects),
            "projects": projects,
            "total_tasks": total_tasks,
            "open_tasks": open_count,
            "completed_tasks": completed,
            "review_tasks": review,
            "rework_tasks": rework,
            "completion_rate": completion_rate,
            # Separate Box Metrics:
            "normal_tasks_count": normal_total,
            "normal_projects_count": len(normal_projects),
            "normal_projects": normal_projects,
            "normal_completion_rate": normal_completion_rate,
            "recurring_tasks_count": rec_total,
            "recurring_projects_count": len(recurring_projects),
            "recurring_projects": recurring_projects,
            "recurring_completion_rate": rec_completion_rate,
        })
    return Response(data)


@api_view(["GET", "POST", "DELETE"])
@permission_classes([IsAuthenticated])
def get_department_projects(request):
    """
    GET /api/tasks/departments/projects/?department=...&mode=normal|recurring|all
    Returns project cards within a specific department.
    """
    dept = request.query_params.get("department", "").strip()
    mode = request.query_params.get("mode", "all").strip().lower()
    if request.method == "POST":
        employee = _current_employee(request)
        if not (_is_admin(request) or employee):
            return Response({"detail": "Only signed-in employees and admins can create projects."}, status=status.HTTP_403_FORBIDDEN)
        dept = str(request.data.get("department") or "").strip()
        project_name = str(request.data.get("project_name") or "").strip()
        project_mode = str(request.data.get("mode") or "normal").strip().lower()
        workspace_scope = str(request.data.get("workspace_scope") or "mine").strip().lower()
        if not dept or not project_name:
            return Response({"detail": "Department and project name are required."}, status=status.HTTP_400_BAD_REQUEST)
        if employee and dept.casefold() != (employee.department or "").strip().casefold() and not (_is_tl(request) and workspace_scope in {"department", "department_mine"}):
            return Response({"detail": "You can only create projects in your own department."}, status=status.HTTP_403_FORBIDDEN)
        if project_mode not in (TaskProject.Mode.NORMAL, TaskProject.Mode.RECURRING):
            return Response({"detail": "Mode must be normal or recurring."}, status=status.HTTP_400_BAD_REQUEST)
        project_defaults = {"created_by_admin": request.user.instance} if _is_admin(request) else {"created_by_employee": employee}
        project, created = TaskProject.objects.get_or_create(
            department=dept,
            project_name=project_name,
            mode=project_mode,
            defaults=project_defaults,
        )
        return Response(
            {
                "project_name": project.project_name,
                "department": project.department,
                "mode": project.mode,
                "created_by_admin": project.created_by_admin_id,
                "created_by_employee": project.created_by_employee_id,
            },
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    if request.method == "DELETE":
        if not (_is_admin(request) or _is_tl(request)):
            return Response({"detail": "Only the project creator can delete projects."}, status=status.HTTP_403_FORBIDDEN)

        dept = request.query_params.get("department", "").strip()
        project_name = request.query_params.get("project_name", "").strip()
        project_mode = request.query_params.get("mode", TaskProject.Mode.NORMAL).strip().lower()
        if not dept or not project_name:
            return Response({"detail": "Department and project name are required."}, status=status.HTTP_400_BAD_REQUEST)
        if project_mode not in (TaskProject.Mode.NORMAL, TaskProject.Mode.RECURRING):
            return Response({"detail": "Mode must be normal or recurring."}, status=status.HTTP_400_BAD_REQUEST)

        project = TaskProject.objects.filter(
            department=dept,
            project_name=project_name,
            mode=project_mode,
        ).first()
        if project is None:
            return Response({"detail": "Project not found."}, status=status.HTTP_404_NOT_FOUND)
        is_creator = (
            _is_admin(request) and project.created_by_admin_id == request.user.instance.id
        ) or (
            _is_tl(request) and project.created_by_employee_id == request.user.instance.id
        )
        if not is_creator:
            return Response({"detail": "Only the person who created this project can delete it."}, status=status.HTTP_403_FORBIDDEN)

        from django.db.models import Q
        from ..models import RecurringTaskDefinition

        project_tasks = Task.objects.filter(department=dept, project_name=project_name)
        recurring_definitions = RecurringTaskDefinition.objects.none()
        if project_mode == TaskProject.Mode.RECURRING:
            project_tasks = project_tasks.filter(recurring_source__isnull=False)
            recurring_definitions = RecurringTaskDefinition.objects.filter(
                department=dept,
                project_name=project_name,
            )
        else:
            project_tasks = project_tasks.filter(recurring_source__isnull=True)

        with transaction.atomic():
            work_started_statuses = [
                Task.Status.IN_PROGRESS,
                Task.Status.PAUSED,
                Task.Status.SUBMITTED,
                Task.Status.REWORK_NEEDED,
                Task.Status.RESUBMITTED,
                Task.Status.COMPLETED,
            ]
            has_recorded_work = project_tasks.select_for_update().filter(
                Q(sessions__isnull=False)
                | Q(total_time_taken__gt=0)
                | Q(task_status__in=work_started_statuses)
                | Q(submitted_date__isnull=False)
            ).exists()
            if has_recorded_work:
                return Response(
                    {"detail": "This project can't be deleted because work has already been recorded on one or more tasks."},
                    status=status.HTTP_409_CONFLICT,
                )

            project_tasks.delete()
            recurring_definitions.delete()
            TaskProject.objects.filter(
                department=dept,
                project_name=project_name,
                mode=project_mode,
            ).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    scope = request.query_params.get("scope", "mine").strip().lower()
    if not dept:
        return Response({"detail": "Department parameter is required."}, status=status.HTTP_400_BAD_REQUEST)

    # Assigned work follows the employee's department even if an older task
    # was created from the wrong department page. Keep unassigned/admin tasks
    # under their stored department.
    from django.db.models import Q
    department_work_q = (
        Q(assigned_to__department__iexact=dept)
        | Q(assignments__employee__department__iexact=dept)
        | Q(assigned_to__isnull=True, assignments__isnull=True, department__iexact=dept)
        | Q(assigned_to_admin__isnull=False, department__iexact=dept)
    )
    tasks_qs = Task.objects.filter(department_work_q)
    if scope == "team":
        if not _is_tl(request):
            return Response({"detail": "Team Lead access is required."}, status=status.HTTP_403_FORBIDDEN)
    elif scope == "department":
        if not (_is_admin(request) or _is_tl(request)):
            return Response({"detail": "Department task access is restricted to admins and team leads."}, status=status.HTTP_403_FORBIDDEN)
        tasks_qs = Task.objects.filter(department__iexact=dept)
    elif scope == "department_mine":
        if not _is_tl(request):
            return Response({"detail": "Team Lead access is required."}, status=status.HTTP_403_FORBIDDEN)
        current_tl = _current_employee(request)
        tasks_qs = Task.objects.filter(department_work_q, assigned_by_employee=current_tl).distinct()
    elif not _is_admin(request):
        employee = _current_employee(request)
        if employee is None:
            return Response([], status=status.HTTP_200_OK)
        tasks_qs = tasks_qs.filter(assigned_to=employee)
    if mode == "normal":
        tasks_qs = tasks_qs.filter(recurring_source__isnull=True)
    elif mode == "recurring":
        tasks_qs = tasks_qs.filter(recurring_source__isnull=False)

    project_names = list(
        tasks_qs.exclude(project_name="")
        .values_list("project_name", flat=True)
        .distinct()
        .order_by("project_name")
    )

    # Empty projects have no task rows to derive their names from. Include
    # persisted project records for the admin workspace so they survive reloads.
    employee = _current_employee(request)
    if _is_admin(request) or scope in {"department", "department_mine"}:
        saved_projects = TaskProject.objects.filter(department=dept)
        if not _is_admin(request) and scope == "department_mine":
            saved_projects = saved_projects.filter(created_by_employee=employee)
        elif not _is_admin(request) and scope != "department":
            saved_projects = saved_projects.filter(created_by_employee=employee)
        if mode in (TaskProject.Mode.NORMAL, TaskProject.Mode.RECURRING):
            saved_projects = saved_projects.filter(mode=mode)
        saved_project_creators = {
            name: {"created_by_admin": admin_id, "created_by_employee": employee_id}
            for name, admin_id, employee_id in saved_projects.values_list(
                "project_name", "created_by_admin_id", "created_by_employee_id"
            )
        }
        project_names = sorted(set(project_names) | set(saved_projects.values_list("project_name", flat=True)))
    else:
        saved_project_creators = {}

    has_unassigned = tasks_qs.filter(project_name="").exists()
    all_projects = list(project_names)
    if has_unassigned:
        all_projects.append("General Tasks")

    projects_data = []
    for proj in all_projects:
        if proj == "General Tasks":
            p_tasks = tasks_qs.filter(project_name="")
        else:
            p_tasks = tasks_qs.filter(project_name=proj)

        total_p = p_tasks.count()
        completed_p = p_tasks.filter(task_status=Task.Status.COMPLETED).count()
        review_p = p_tasks.filter(task_status__in=[Task.Status.SUBMITTED, Task.Status.RESUBMITTED]).count()
        rework_p = p_tasks.filter(task_status=Task.Status.REWORK_NEEDED).count()
        open_p = p_tasks.filter(task_status__in=[
            Task.Status.NOT_STARTED,
            Task.Status.IN_PROGRESS,
            Task.Status.PAUSED,
            Task.Status.ON_HOLD,
            Task.Status.SUBMITTED,
            Task.Status.RESUBMITTED
        ]).count()

        assignee_names = list(
            p_tasks.exclude(assigned_to__isnull=True)
            .values_list("assigned_to__name", flat=True)
            .distinct()
        )
        admin_assignees = list(
            p_tasks.exclude(assigned_to_admin__isnull=True)
            .values_list("assigned_to_admin__name", flat=True)
            .distinct()
        )
        all_assignees = sorted(list(set(assignee_names + admin_assignees)))

        completion_rate = round((completed_p / total_p * 100), 1) if total_p > 0 else 0

        projects_data.append({
            "project_name": proj,
            "department": dept,
            "created_by_admin": (saved_project_creators.get(proj) or {}).get("created_by_admin"),
            "created_by_employee": (saved_project_creators.get(proj) or {}).get("created_by_employee"),
            "total_tasks": total_p,
            "open_tasks": open_p,
            "completed_tasks": completed_p,
            "review_tasks": review_p,
            "rework_tasks": rework_p,
            "completion_rate": completion_rate,
            "assignees": all_assignees,
        })

    return Response(projects_data)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_project_tasks(request):
    """
    GET /api/tasks/project_tasks/?project_name=...&department=...&mode=normal|recurring|all
    Returns full task items for a specific project.
    """
    from django.db.models import F, Q

    project_name = request.query_params.get("project_name", "").strip()
    department = request.query_params.get("department", "").strip()
    mode = request.query_params.get("mode", "all").strip().lower()
    bucket = request.query_params.get("bucket", "all").strip().lower()
    scope = request.query_params.get("scope", "mine").strip().lower()
    outcome_status = request.query_params.get("outcome_status", "").strip().lower()
    notification_task_id = request.query_params.get("task_id", "")
    notification_task_q = Q(pk=int(notification_task_id)) if notification_task_id.isdigit() else Q(pk__isnull=True)

    if mode == "interteam":
        from .interteam_views import get_interteam_tasks_response
        return get_interteam_tasks_response(request)

    if mode == "recurring":
        from .recurring import generate_recurring_tasks
        generate_recurring_tasks()

    qs = task_list_queryset()
    if _is_admin(request) and scope in {"department", "department_mine", "department_requests"}:
        if scope == "department_requests":
            qs = qs.filter(
                department_request_status=Task.DepartmentRequestStatus.PENDING,
                assigned_to__isnull=False,
                created_by_employee__isnull=False,
            ).exclude(created_by_employee__department__iexact=F("department"))
        elif scope == "department_mine":
            return Response({"detail": "This task scope is only available to team leads."}, status=status.HTTP_403_FORBIDDEN)
        else:
            qs = qs.filter(department__iexact=department)
    elif not _is_admin(request):
        employee = _current_employee(request)
        if employee is None:
            return Response([], status=status.HTTP_200_OK)
        if scope == "department_requests":
            if not _is_tl(request):
                return Response({"detail": "Team Lead access is required."}, status=status.HTTP_403_FORBIDDEN)
            request_status = request.query_params.get("request_status", "pending").strip().lower()
            if request_status not in {"pending", "rejected"}:
                return Response({"detail": "Request status must be pending or rejected."}, status=status.HTTP_400_BAD_REQUEST)
            if department.casefold() != (employee.department or "").strip().casefold():
                return Response({"detail": "You can only view requests for your department."}, status=status.HTTP_403_FORBIDDEN)
            if request_status == "pending":
                from tasks.notification_utils import route_pending_department_requests
                route_pending_department_requests(employee.department)
            if request_status == "pending":
                qs = qs.filter(
                    department__iexact=employee.department,
                    department_request_status=request_status,
                    department_request_recipient=employee,
                    assigned_to__isnull=False,
                    created_by_employee__isnull=False,
                ).exclude(created_by_employee__department__iexact=employee.department)
            else:
                # Rejected requests return to the originating TL's department
                # and are visible to the TL who created the request.
                qs = qs.filter(
                    department_request_status=request_status,
                    created_by_employee=employee,
                ).exclude(created_by_employee__department__iexact=F("department"))
        elif scope == "department":
            if not _is_tl(request):
                return Response({"detail": "Team Lead access is required."}, status=status.HTTP_403_FORBIDDEN)
            if not department:
                return Response({"detail": "Department is required."}, status=status.HTTP_400_BAD_REQUEST)
            qs = qs.filter(department__iexact=department)
        elif scope == "department_mine":
            if not _is_tl(request):
                return Response({"detail": "Team Lead access is required."}, status=status.HTTP_403_FORBIDDEN)
            if not department:
                return Response({"detail": "Department is required."}, status=status.HTTP_400_BAD_REQUEST)
            if outcome_status:
                if outcome_status not in {"approved", "rejected"}:
                    return Response({"detail": "Outcome status must be approved or rejected."}, status=status.HTTP_400_BAD_REQUEST)
                qs = qs.filter(
                    # Outcomes stay under the department the request targeted.
                    # The logged-in TL is still restricted to requests they created.
                    department__iexact=department,
                    created_by_employee=employee,
                    department_request_status=outcome_status,
                ).exclude(created_by_employee__department__iexact=F("department"))
            else:
                department_work_q = (
                    Q(assigned_to__department__iexact=department)
                    | Q(assignments__employee__department__iexact=department)
                    | Q(assigned_to__isnull=True, assignments__isnull=True, department__iexact=department)
                    | Q(assigned_to_admin__isnull=False, department__iexact=department)
                )
                qs = qs.filter(department_work_q, assigned_by_employee=employee).exclude(
                    department_request_status=Task.DepartmentRequestStatus.REJECTED
                ).distinct()
        elif scope == "team":
            if not _is_tl(request):
                return Response({"detail": "Team Lead access is required."}, status=status.HTTP_403_FORBIDDEN)
            department_work_q = (
                Q(assigned_to__department__iexact=department)
                | Q(assignments__employee__department__iexact=department)
                | Q(assigned_to__isnull=True, assignments__isnull=True, department__iexact=department)
                | Q(assigned_to_admin__isnull=False, department__iexact=department)
            )
            qs = qs.filter(department_work_q).distinct()
        else:
            if _is_tl(request):
                # The personal Tasks workspace contains the TL's own workload.
                # Work assigned to reports belongs in Team Tasks.
                mine_q = Q(assigned_to=employee)
                if notification_task_id.isdigit():
                    mine_q |= Q(pk=int(notification_task_id), assigned_by_employee=employee)
                qs = qs.filter(mine_q)
            else:
                # Personal Tasks contains only this employee's own assigned
                # workload. Tasks created for reports belong in Team Tasks.
                personal_tasks = Q(assigned_to=employee)
                if notification_task_id.isdigit():
                    personal_tasks |= Q(pk=int(notification_task_id), assigned_by_employee=employee)
                qs = qs.filter(personal_tasks)
        qs = qs.order_by(
            F("due_date").asc(nulls_last=True), F("due_time").asc(nulls_last=True), "id"
        )
    else:
        qs = qs.order_by("-assigned_date", "-id")
    if not _is_admin(request) and scope not in {"department_requests", "department_mine"} and bucket != "external":
        # A cross-department task is only part of the employee's workload once
        # the destination TL approves it. Pending requests live in External
        # Task, while rejected requests remain visible only in creator outcomes.
        rejected_external_q = Q(
            department_request_status=Task.DepartmentRequestStatus.REJECTED,
            created_by_employee__isnull=False,
        ) & ~Q(created_by_employee__department__iexact=F("department"))
        qs = qs.exclude(
            Q(department_request_status=Task.DepartmentRequestStatus.PENDING)
            | rejected_external_q
        )
    # Employee personal workspaces follow task ownership across departments;
    # filtering by the employee's current department can hide a task that was
    # correctly assigned to them (for example after a department change).
    if department and scope not in {"team", "department", "department_mine", "department_requests"} and _is_admin(request):
        qs = qs.filter(department=department)
    if project_name:
        if project_name == "General Tasks":
            qs = qs.filter(project_name="")
        else:
            qs = qs.filter(project_name=project_name)

    if mode == "normal":
        qs = qs.filter(recurring_source__isnull=True, inter_team_workflow__isnull=True)
    elif mode == "recurring":
        qs = qs.filter(recurring_source__isnull=False, inter_team_workflow__isnull=True)
    else:
        qs = qs.filter(inter_team_workflow__isnull=True)

    external_task_q = Q(
        department_request_status=Task.DepartmentRequestStatus.APPROVED,
        created_by_employee__isnull=False,
    ) & ~Q(created_by_employee__department__iexact=F("department"))
    approved_external_task_q = Q(
        department_request_status=Task.DepartmentRequestStatus.APPROVED,
        created_by_employee__isnull=False,
    ) & ~Q(created_by_employee__department__iexact=F("department"))
    if bucket == "active":
        qs = qs.filter(~Q(task_status__in=[
            Task.Status.SUBMITTED,
            Task.Status.RESUBMITTED,
            Task.Status.COMPLETED,
            Task.Status.CANCELLED,
        ]) | notification_task_q)
    elif bucket == "submitted":
        if _is_admin(request):
            return Response({"detail": "Admins should use the review queue."}, status=status.HTTP_403_FORBIDDEN)
        qs = qs.filter(Q(task_status__in=[
            Task.Status.SUBMITTED,
            Task.Status.RESUBMITTED,
        ]) | notification_task_q)
    elif bucket == "review":
        if not _is_admin(request) and scope not in {"team", "department_mine"}:
            return Response({"detail": "Only admins and team leads can access the review queue."}, status=status.HTTP_403_FORBIDDEN)
        qs = qs.filter(Q(task_status__in=[
            Task.Status.SUBMITTED,
            Task.Status.RESUBMITTED,
        ]) | Q(assignments__isnull=False) | notification_task_q).distinct()
        if not _is_admin(request) and scope == "department_mine":
            # In another department, the selected reporter owns the review
            # queue regardless of the assignee's normal Reporting To value.
            qs = qs.filter(assigned_by_employee=employee).distinct()
    elif bucket == "completed":
        qs = qs.filter(Q(task_status=Task.Status.COMPLETED) | notification_task_q)
    elif bucket == "backlog":
        qs = qs.filter(Q(assigned_to__isnull=True, assigned_to_admin__isnull=True) | notification_task_q)
    elif bucket == "external":
        qs = qs.filter(external_task_q)

    if bucket != "external" and scope == "department_mine" and not outcome_status:
        # Keep the originating TL's pending request visible on their board;
        # once approved, external work moves to the assignee's External tab.
        qs = qs.exclude(approved_external_task_q)
    elif bucket != "external" and scope not in {"department_requests", "department_mine"}:
        qs = qs.exclude(external_task_q)

    if bucket in {"review", "completed"}:
        rows = []
        for task in qs.prefetch_related("assignments"):
            assignments = list(task.assignments.all())
            if not _is_admin(request) and scope == "team":
                assignments = [
                    item for item in assignments
                    if item.employee_id
                    and item.employee.is_active
                    and item.employee.department.strip().casefold() == department.strip().casefold()
                ]
            elif not _is_admin(request) and scope == "department_mine":
                assignments = [
                    item for item in assignments
                    if item.employee_id
                    and item.employee.is_active
                    and task.assigned_by_employee_id == employee.id
                ]
            if assignments:
                if bucket == "completed":
                    rows.extend(serialize_assignment_task(item) for item in assignments if item.status == TaskAssignment.Status.COMPLETED)
                else:
                    ready = {TaskAssignment.Status.SUBMITTED, TaskAssignment.Status.RESUBMITTED, TaskAssignment.Status.COMPLETED}
                    if all(item.status in ready for item in assignments):
                        rows.extend(serialize_assignment_task(item) for item in assignments if item.status in {TaskAssignment.Status.SUBMITTED, TaskAssignment.Status.RESUBMITTED})
            elif task.task_status in (Task.Status.SUBMITTED, Task.Status.RESUBMITTED):
                if bucket == "review":
                    rows.append(TaskListSerializer(task).data)
            elif bucket == "completed" and task.task_status == Task.Status.COMPLETED:
                rows.append(TaskListSerializer(task).data)
        return Response(rows)
    return Response(TaskListSerializer(qs, many=True).data)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def decide_department_request(request, pk):
    """Approve or reject a pending cross-department task request."""
    decision = str(request.data.get("decision") or "").strip().lower()
    if decision not in {"approve", "reject"}:
        return Response({"detail": "Decision must be approve or reject."}, status=status.HTTP_400_BAD_REQUEST)
    is_admin = _is_admin(request)
    if not is_admin and not _is_tl(request):
        return Response({"detail": "Only an admin or receiving team lead can decide department requests."}, status=status.HTTP_403_FORBIDDEN)
    employee = _current_employee(request)
    decision_actor = request.user.instance
    decision_actor_name = decision_actor.name
    with transaction.atomic():
        task = get_object_or_404(Task.objects.select_for_update(), pk=pk)
        creator = task.created_by_employee
        if (
            not creator
            or not task.assigned_to_id
            or not task.department
            or (creator.department or "").strip().casefold() == task.department.strip().casefold()
            or (not is_admin and (
                task.department.strip().casefold() != (employee.department or "").strip().casefold()
                or task.department_request_recipient_id != employee.id
            ))
        ):
            return Response({"detail": "This task is not a request for your department."}, status=status.HTTP_403_FORBIDDEN)
        if task.department_request_status != Task.DepartmentRequestStatus.PENDING:
            return Response({"detail": "This department request has already been decided."}, status=status.HTTP_409_CONFLICT)

        task.department_request_status = (
            Task.DepartmentRequestStatus.APPROVED
            if decision == "approve"
            else Task.DepartmentRequestStatus.REJECTED
        )
        task.department_request_decided_by = employee
        task.department_request_decided_at = timezone.now()
        if decision == "reject":
            if task.recurring_source_id:
                definition = task.recurring_source
                definition.assigned_to = None
                definition.assigned_to_admin = None
                definition.save(update_fields=["assigned_to", "assigned_to_admin"])
                definition.generated_tasks.filter(
                    task_status=Task.Status.NOT_STARTED,
                    generated_for_date__gte=timezone.localdate(),
                ).exclude(pk=task.pk).update(
                    assigned_to=None,
                    assigned_to_admin=None,
                    department_request_status=Task.DepartmentRequestStatus.REJECTED,
                    department_request_decided_by=employee,
                    department_request_recipient=employee,
                    department_request_decided_at=task.department_request_decided_at,
                )
        task.save(update_fields=[
            "department_request_status", "department_request_decided_by",
            "department_request_decided_at", "last_activity",
        ])
        log_activity(
            task,
            request.user,
            ActivityLog.Action.EDITED,
            details={"department_request_decision": decision, "decided_by": decision_actor_name},
        )

    event_type = (
        Notification.EventType.REQUEST_APPROVED
        if decision == "approve"
        else Notification.EventType.REQUEST_REJECTED
    )
    decision_label = "approved" if decision == "approve" else "rejected"
    action_url = department_task_notification_url(
        task,
        view="all",
        department=task.department,
        tab="approved_requests" if decision == "approve" else "rejected_requests",
    )
    send_notification(
        recipient=creator,
        title=f"Department task request {decision_label}",
        message=f"{decision_actor_name} {decision_label} your request for '{task.task_name}'.",
        event_type=event_type,
        action_url=action_url,
        sender_name=decision_actor_name,
    )
    interteam_activated = False
    if task.inter_team_workflow_id:
        from ..interteam import department_request_approved, department_request_rejected
        if decision == "approve":
            interteam_activated = department_request_approved(task)
        else:
            department_request_rejected(task)

    if decision == "approve" and task.assigned_to_id and (not task.inter_team_workflow_id or interteam_activated):
        assignee_task_path = "/employee/interteam_tasks" if task.inter_team_workflow_id else "/employee/recurring_tasks" if task.recurring_source_id else "/employee/normal_tasks"
        send_notification(
            recipient=task.assigned_to,
            title="External task approved",
            message=f"Your external task '{task.task_name}' was approved and is ready to work on.",
            event_type=Notification.EventType.TASK_ASSIGNED,
            action_url=f"{assignee_task_path}?tab={'list' if task.inter_team_workflow_id else 'external'}&task={task.pk}",
            sender_name=decision_actor_name,
        )
    return Response(TaskListSerializer(task).data, status=status.HTTP_200_OK)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def quick_create_task(request):
    """
    POST /api/tasks/quick_create/
    Jira-style quick create supporting all fields:
    task_name, project_name, department, assigned_to, assigned_to_admin, priority, task_status,
    start_date, due_date, due_time, allotted_hours, allotted_minutes, allotted_time,
    reporter_type, reporter_id, reporter, task_details
    """
    from django.utils import timezone
    from django.db.models import Q
    from accounts.models import Admin, Employee

    if not _is_admin(request) and not _employee_is_checked_in(request):
        return Response({"detail": "Check in before creating a task."}, status=status.HTTP_403_FORBIDDEN)

    task_name = str(request.data.get("task_name") or "").strip()
    if not task_name:
        return Response({"detail": "Task name is required."}, status=status.HTTP_400_BAD_REQUEST)

    project_name = str(request.data.get("project_name") or "").strip()
    department = str(request.data.get("department") or "").strip()
    priority = request.data.get("priority") or "medium"
    status_val = request.data.get("task_status") or "not_started"
    assignees_data = request.data.get("assignees")
    if assignees_data is not None and not isinstance(assignees_data, list):
        return Response({"detail": "Assignees must be a list."}, status=status.HTTP_400_BAD_REQUEST)
    is_multi_assignee = bool(assignees_data)
    assigned_to_id = request.data.get("assigned_to")
    assigned_to_admin_id = request.data.get("assigned_to_admin")
    current_employee = _current_employee(request)
    workspace_scope = str(request.data.get("workspace_scope") or "mine").strip().lower()
    if workspace_scope in {"department", "department_mine"} and not _is_tl(request):
        return Response({"detail": "Only team leads can create tasks on another department board."}, status=status.HTTP_403_FORBIDDEN)
    # Tasks created from an employee's personal workspace must belong to that
    # employee, regardless of any client-supplied assignee. Team Leads can
    # delegate from their team or department workspaces, and department tasks
    # may remain unassigned until an assignee is selected.
    if current_employee and is_multi_assignee and (not _is_tl(request) or workspace_scope not in {"team", "department", "department_mine"}):
        return Response({"detail": "Only admins or team leads creating from a team or department workspace can assign a task to multiple people."}, status=status.HTTP_403_FORBIDDEN)
    if current_employee and not is_multi_assignee and (not _is_tl(request) or workspace_scope not in {"team", "department", "department_mine"}):
        assigned_to_id = current_employee.id
        assigned_to_admin_id = None
    start_date = request.data.get("start_date") or None
    due_date = request.data.get("due_date") or None
    due_time = parse_due_time(request.data.get("due_time"))
    task_details = str(request.data.get("task_details") or "").strip()

    # Resolve each normal-task assignee and their individual hour allocation.
    validated_assignees = []
    if is_multi_assignee:
        if len(assignees_data) < 2:
            return Response({"detail": "Select at least two people for a multi-assignee task."}, status=status.HTTP_400_BAD_REQUEST)
        seen_assignee_ids = set()
        from decimal import Decimal, InvalidOperation
        for item in assignees_data:
            if not isinstance(item, dict):
                return Response({"detail": "Each assignee must include an employee ID and allotted time."}, status=status.HTTP_400_BAD_REQUEST)
            try:
                employee_id = int(item.get("employee_id"))
                person_hours = Decimal(str(item.get("allotted_time", "")))
            except (TypeError, ValueError, InvalidOperation):
                return Response({"detail": "Each assignee needs a valid employee ID and allotted time."}, status=status.HTTP_400_BAD_REQUEST)
            if employee_id in seen_assignee_ids:
                return Response({"detail": "An employee can only be assigned once to the same task."}, status=status.HTTP_400_BAD_REQUEST)
            if not person_hours.is_finite() or person_hours < 0 or person_hours > Decimal("999999.99"):
                return Response({"detail": "Each assignee's allotted time must be between 0 and 999999.99 hours."}, status=status.HTTP_400_BAD_REQUEST)
            seen_assignee_ids.add(employee_id)
            employee_query = Employee.objects.filter(pk=employee_id, is_active=True)
            if _is_tl(request):
                if workspace_scope in {"department", "department_mine"}:
                    if not department:
                        return Response({"detail": "Select the destination department."}, status=status.HTTP_400_BAD_REQUEST)
                    employee_query = employee_query.filter(department__iexact=department)
                else:
                    employee_query = employee_query.filter(department__iexact=current_employee.department)
            employee = employee_query.first()
            if employee is None:
                return Response({"detail": "Choose active employees you are authorized to assign."}, status=status.HTTP_403_FORBIDDEN)
            validated_assignees.append((employee, person_hours))
        assigned_to_id = None
        assigned_to_admin_id = None

    # Calculate the task total from individual allocations when multi-assigned.
    allotted_time = 1.0
    try:
        if is_multi_assignee:
            allotted_time = round(float(sum((hours for _, hours in validated_assignees), start=Decimal("0"))), 2)
        elif "allotted_hours" in request.data or "allotted_minutes" in request.data:
            h = float(request.data.get("allotted_hours") or 0)
            m = float(request.data.get("allotted_minutes") or 0)
            if h < 0 or m < 0 or m >= 60:
                return Response({"detail": "Enter non-negative hours and minutes from 0 to 59."}, status=status.HTTP_400_BAD_REQUEST)
            allotted_time = round(h + (m / 60.0), 2)
        elif "allotted_time" in request.data and request.data.get("allotted_time") is not None:
            allotted_time = float(request.data.get("allotted_time"))
    except (ValueError, TypeError, OverflowError):
        return Response({"detail": "Allotted time must be a valid number."}, status=status.HTTP_400_BAD_REQUEST)

    if not math.isfinite(allotted_time) or allotted_time < 0 or allotted_time > 999999.99:
        return Response({"detail": "Allotted time must be between 0 and 999999.99 hours."}, status=status.HTTP_400_BAD_REQUEST)

    # Assignee: if assigned_to_admin_id, target Admin; if assigned_to_id passed, use Employee
    emp = None
    target_admin = None
    if assigned_to_admin_id:
        target_admin = Admin.objects.filter(pk=assigned_to_admin_id).first()
    elif assigned_to_id:
        emp = Employee.objects.filter(pk=assigned_to_id).first()

    if _is_tl(request):
        current_tl = current_employee
        if assigned_to_admin_id:
            return Response({"detail": "Team Leads can only assign tasks to their direct reports."}, status=status.HTTP_400_BAD_REQUEST)
        if assigned_to_id:
            if workspace_scope in {"department", "department_mine"}:
                if not department:
                    return Response({"detail": "Select the destination department."}, status=status.HTTP_400_BAD_REQUEST)
                emp = Employee.objects.filter(
                    pk=assigned_to_id, is_active=True, department__iexact=department
                ).first()
                if emp is None:
                    return Response({"detail": "Choose an active employee from the selected department."}, status=status.HTTP_403_FORBIDDEN)
            else:
                # A department's assignee list is based on department
                # membership. The selected reporter determines which TL owns
                # the reporting and review workflow.
                emp = Employee.objects.filter(
                    pk=assigned_to_id,
                    is_active=True,
                    department__iexact=current_tl.department,
                ).first()
                if emp is None:
                    return Response({"detail": "Choose an active employee from your department."}, status=status.HTTP_403_FORBIDDEN)
        target_admin = None

    if emp and not department:
        department = emp.department

    # Reporter resolution (can pass reporter_type + reporter_id, or "reporter": "admin_1" / "tl_3")
    reporter_type = request.data.get("reporter_type")
    reporter_id = request.data.get("reporter_id")
    reporter_raw = request.data.get("reporter")
    if reporter_raw and not reporter_type:
        raw_str = str(reporter_raw)
        if raw_str.startswith("admin_"):
            reporter_type = "admin"
            try:
                reporter_id = int(raw_str.replace("admin_", ""))
            except ValueError:
                pass
        elif raw_str.startswith("tl_") or raw_str.startswith("emp_"):
            reporter_type = "tl"
            try:
                reporter_id = int(raw_str.replace("tl_", "").replace("emp_", ""))
            except ValueError:
                pass

    assigned_by_admin = None
    assigned_by_employee = None

    if reporter_type == "admin" and reporter_id:
        assigned_by_admin = Admin.objects.filter(pk=reporter_id).first()
    elif reporter_type in ["tl", "employee"] and reporter_id:
        assigned_by_employee = Employee.objects.filter(pk=reporter_id).first()

    # A single-assignee task belongs to the assignee's department. This keeps
    # it out of the department page it was created from when those differ.
    if emp and emp.department:
        department = emp.department

    with transaction.atomic():
        task = Task.objects.create(
            task_name=task_name,
            task_details=task_details,
            project_name=project_name,
            department=department or (validated_assignees[0][0].department if validated_assignees else ""),
            priority=priority,
            task_status=status_val,
            assigned_to=emp,
            assigned_to_admin=target_admin,
            assigned_by_admin=assigned_by_admin,
            assigned_by_employee=assigned_by_employee,
            created_by_admin=request.user.instance if _is_admin(request) else None,
            created_by_employee=None if _is_admin(request) else request.user.instance,
            department_request_status=(
                Task.DepartmentRequestStatus.PENDING
                if current_employee and emp and department.casefold() != (current_employee.department or "").strip().casefold()
                else Task.DepartmentRequestStatus.NOT_REQUESTED
            ),
            start_date=start_date,
            assigned_date=timezone.localdate(),
            due_date=due_date,
            due_time=due_time,
            allotted_time=allotted_time,
        )
        if is_multi_assignee:
            TaskAssignment.objects.bulk_create([
                TaskAssignment(task=task, employee=employee, allotted_time=person_hours)
                for employee, person_hours in validated_assignees
            ])

    log_activity(
        task,
        request.user,
        ActivityLog.Action.CREATED,
        to_status=task.task_status,
        details={"assigned_to": task.assignee_name, "priority": task.priority},
    )
    assignee = task.assigned_to or task.assigned_to_admin
    notify_department_request_created(task)
    if assignee and task.department_request_status != Task.DepartmentRequestStatus.PENDING:
        sender = getattr(request.user.instance, "name", "Management")
        send_notification(
            recipient=assignee,
            title="New Task Assigned",
            message=f"{sender} assigned you a new task: '{task.task_name}' (Priority: {task.priority.capitalize()}).",
            event_type=Notification.EventType.TASK_ASSIGNED,
            action_url=task_notification_url(task, assignee),
            sender_name=sender,
        )

    if is_multi_assignee:
        sender = getattr(request.user.instance, "name", "Management")
        for employee, person_hours in validated_assignees:
            send_notification(
                recipient=employee,
                title="New Task Assigned",
                message=f"{sender} assigned you '{task.task_name}' ({person_hours} hours).",
                event_type=Notification.EventType.TASK_ASSIGNED,
                action_url=task_notification_url(task, employee),
                sender_name=sender,
            )

    return Response(TaskListSerializer(task).data, status=status.HTTP_201_CREATED)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_all_employees(request):
    """GET /api/tasks/get_all_employees/?department=Engineering"""
    employees = Employee.objects.all()
    department = request.query_params.get("department")
    scope = request.query_params.get("scope", "").strip().lower()
    if scope == "team":
        if not _is_tl(request):
            return Response({"detail": "Team Lead access is required."}, status=status.HTTP_403_FORBIDDEN)
        employees = employees.filter(department__iexact=department or _current_employee(request).department, is_active=True)
    elif scope in {"department", "department_mine"}:
        if not _is_tl(request):
            return Response({"detail": "Team Lead access is required."}, status=status.HTTP_403_FORBIDDEN)
        if not department:
            return Response({"detail": "Department is required."}, status=status.HTTP_400_BAD_REQUEST)
        employees = employees.filter(department__iexact=department, is_active=True)
    if department:
        employees = employees.filter(department=department)
    employees = employees.order_by("name", "id")
    data = [{
        "id": e.id,
        "name": e.name,
        "department": e.department,
        "role": e.role,
        "team_lead_slot": e.team_lead_slot,
    } for e in employees]
    return Response(data)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_priority_choices(request):
    """GET /api/tasks/get_priority_choices/"""
    return Response([{"value": value, "label": label} for value, label in Task.Priority.choices])

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_all_admins(request):
    """GET /api/tasks/get_all_admins/ — dropdown source for admins."""
    from accounts.models import Admin
    admins = Admin.objects.filter(is_active=True).order_by("name")
    return Response([{"id": a.id, "name": a.name} for a in admins])

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_all_reporters(request):
    """
    GET /api/tasks/get_all_reporters/?department=Engineering
    Returns active admins and active Team Leads for the requested department.
    """
    from accounts.models import Admin
    admins = Admin.objects.filter(is_active=True).order_by("name")
    department = request.query_params.get("department", "").strip()
    team_leads = Employee.objects.filter(
        is_active=True,
        role__iregex=r"^(tl|team lead)$",
    )
    team_leads = team_leads.order_by("name")

    report_to_ids = Employee.objects.filter(is_active=True, belong_to_tl__isnull=False)
    if department:
        report_to_ids = report_to_ids.filter(department__iexact=department)
    report_to_ids = set(report_to_ids.values_list("belong_to_tl_id", flat=True))
    current_employee = _current_employee(request)
    if current_employee and current_employee.belong_to_tl_id:
        report_to_ids.add(current_employee.belong_to_tl_id)
    team_lead_ids = set(team_leads.values_list("id", flat=True))
    reporting_employees = Employee.objects.filter(
        pk__in=report_to_ids - team_lead_ids,
        is_active=True,
    ).order_by("name")

    reporters = []
    for a in admins:
        reporters.append({
            "id": a.id,
            "name": a.name,
            "type": "admin",
            "role": "Administrator",
            "label": f"{a.name} (Admin)",
            "key": f"admin_{a.id}",
        })
    for employee in team_leads:
        slot_label = f"TL - {employee.team_lead_slot}: " if employee.team_lead_slot else "TL: "
        department_label = f" ({employee.department})" if employee.department else ""
        reporters.append({
            "id": employee.id,
            "name": employee.name,
            "type": "tl",
            "role": "Team Lead",
            "department": employee.department,
            "team_lead_slot": employee.team_lead_slot,
            "label": f"{slot_label}{employee.name}{department_label}",
            "key": f"tl_{employee.id}",
        })
    for employee in reporting_employees:
        reporters.append({
            "id": employee.id,
            "name": employee.name,
            "type": "tl",
            "role": "Reporting To",
            "label": f"{employee.name} (Reporting To)",
            "key": f"tl_{employee.id}",
        })
    return Response(reporters)

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_admin_my_tasks(request):
    """GET /api/tasks/admin_my_tasks/ — tasks a TL assigned TO this logged-in admin."""
    if not _is_admin(request):
        return Response({"detail": "Admins only."}, status=status.HTTP_403_FORBIDDEN)
    admin = request.user.instance
    tasks = task_list_queryset().filter(assigned_to_admin=admin)
    return Response(TaskListSerializer(tasks, many=True).data)

@api_view(["PATCH", "PUT"])
@permission_classes([IsAuthenticated])
def edit_task(request, pk):
    """
    PATCH /api/tasks/<int:pk>/edit/
    Full task edit endpoint.
    Prefilled with existing task data, allows changing any detail including assigned_to.
    Guarantees that task_id and sub_task_id remain identical.
    """
    try:
        task = get_object_or_404(Task, pk=pk)
        if task.task_status == Task.Status.COMPLETED:
            return Response({"detail": "Completed tasks are locked and cannot be edited."}, status=status.HTTP_409_CONFLICT)
        actor_kind, actor = _current_task_actor(request)
        is_creator = (
            actor_kind == "admin" and task.created_by_admin_id == actor.id
        ) or (
            actor_kind == "employee" and task.created_by_employee_id == actor.id
        )
        data = request.data
        assignment = None
        raw_assignment_id = data.get("assignment_id")
        if raw_assignment_id not in (None, ""):
            try:
                assignment = task.assignments.select_related("employee", "admin").get(pk=int(raw_assignment_id))
            except (TypeError, ValueError, TaskAssignment.DoesNotExist):
                return Response({"detail": "Invalid task assignment."}, status=status.HTTP_404_NOT_FOUND)
            if not is_creator and not (actor_kind == "employee" and assignment.employee_id == actor.id):
                return Response({"detail": "You can only update your own task assignment."}, status=status.HTTP_403_FORBIDDEN)

        status_only = set(data.keys()) - {"assignment_id"} == {"task_status"}
        completed_assignee = task.task_status == Task.Status.COMPLETED and _is_task_assignee(request, task)

        is_cross_department_request = bool(
            task.department_request_status == Task.DepartmentRequestStatus.PENDING
            and task.assigned_to_id
            and task.department
            and task.created_by_employee_id
            and (task.created_by_employee.department or "").strip().casefold() != task.department.casefold()
        )
        is_department_request = is_cross_department_request and (
            (actor_kind == "employee" and _is_tl(request)
             and task.department.casefold() == (actor.department or "").strip().casefold())
            or actor_kind == "admin"
        )
        if is_department_request:
            if set(data.keys()) != {"assigned_to"}:
                return Response({"detail": "Receiving team leads may only change the assignee of a department request."}, status=status.HTTP_403_FORBIDDEN)
            target_employee = Employee.objects.filter(
                pk=data.get("assigned_to"),
                is_active=True,
                department__iexact=task.department,
            ).first()
            if target_employee is None:
                return Response({"detail": "Choose an active employee from the task department."}, status=status.HTTP_400_BAD_REQUEST)

            with transaction.atomic():
                task.assigned_to = target_employee
                task.assigned_to_admin = None
                if task.recurring_source_id:
                    definition = task.recurring_source
                    definition.assigned_to = target_employee
                    definition.assigned_to_admin = None
                    definition.save(update_fields=["assigned_to", "assigned_to_admin"])
                    definition.generated_tasks.filter(
                        task_status=Task.Status.NOT_STARTED,
                        generated_for_date__gte=timezone.localdate(),
                    ).exclude(pk=task.pk).update(assigned_to=target_employee, assigned_to_admin=None)
                task.save(update_fields=["assigned_to", "assigned_to_admin", "last_activity"])
                log_activity(task, request.user, ActivityLog.Action.ASSIGNED, details={"assigned_to": target_employee.name, "department_request": True})
            return Response(TaskListSerializer(task).data, status=status.HTTP_200_OK)

        # Completed work can be reopened or corrected by its assignee. Earlier
        # in the workflow, only the creator edits task details and assignees
        # can change their workflow status.
        if not is_creator and not completed_assignee and not (status_only and _is_task_assignee(request, task)):
            return Response({"detail": "Only the task creator can edit its details."}, status=status.HTTP_403_FORBIDDEN)

        requested_task_status = data.get("task_status") if "task_status" in data else None
        if requested_task_status and requested_task_status not in Task.Status.values:
            return Response({"detail": "Invalid task status."}, status=status.HTTP_400_BAD_REQUEST)

        # Store previous IDs to strictly ensure task_id and sub_task_id are NEVER changed
        original_task_id = task.task_id
        original_sub_task_id = task.sub_task_id

        # Handle assignee change
        assignee_changed = False
        if "assigned_to" in data:
            new_emp_id = data.get("assigned_to")
            target_emp = Employee.objects.filter(pk=new_emp_id).first() if new_emp_id else None
            if target_emp != task.assigned_to:
                assignee_changed = True
                task.assigned_to = target_emp
                task.assigned_to_admin = None
                if target_emp and target_emp.department:
                    task.department = target_emp.department

        if "assigned_to_admin" in data:
            new_admin_id = data.get("assigned_to_admin")
            from accounts.models import Admin
            target_admin = Admin.objects.filter(pk=new_admin_id).first() if new_admin_id else None
            if target_admin != task.assigned_to_admin:
                assignee_changed = True
                task.assigned_to_admin = target_admin
                task.assigned_to = None
                task.department = ""

        if "project_name" in data:
            task.project_name = str(data.get("project_name") or "").strip()
        if "task_status" in data and data.get("task_status"):
            task.task_status = data["task_status"]
        if "task_name" in data and data.get("task_name"):
            task.task_name = str(data["task_name"]).strip()
        if "task_details" in data:
            task.task_details = str(data.get("task_details") or "").strip()
        if "department" in data:
            dept_val = str(data.get("department") or "").strip()
            if dept_val:
                task.department = dept_val
        if "priority" in data and data.get("priority"):
            task.priority = data["priority"]
        if (_is_admin(request) or is_creator) and ("reporter" in data or "reporter_type" in data):
            reporter_raw = data.get("reporter")
            reporter_type = data.get("reporter_type")
            reporter_id = data.get("reporter_id")
            if reporter_raw and not reporter_type:
                raw_str = str(reporter_raw)
                if raw_str.startswith("admin_"):
                    reporter_type = "admin"
                    try:
                        reporter_id = int(raw_str.replace("admin_", ""))
                    except ValueError:
                        pass
                elif raw_str.startswith("tl_") or raw_str.startswith("emp_"):
                    reporter_type = "tl"
                    try:
                        reporter_id = int(raw_str.replace("tl_", "").replace("emp_", ""))
                    except ValueError:
                        pass

            from accounts.models import Admin
            if reporter_type == "admin" and reporter_id:
                task.assigned_by_admin = Admin.objects.filter(pk=reporter_id).first()
                task.assigned_by_employee = None
            elif reporter_type in ["tl", "employee"] and reporter_id:
                task.assigned_by_employee = Employee.objects.filter(pk=reporter_id).first()
                task.assigned_by_admin = None
        if "start_date" in data:
            task.start_date = data["start_date"] or None
        if "due_date" in data:
            task.due_date = data["due_date"] or None
        if "due_time" in data:
            task.due_time = parse_due_time(data["due_time"])
        if "allotted_time" in data and data.get("allotted_time") is not None:
            try:
                from decimal import Decimal
                task.allotted_time = Decimal(str(data["allotted_time"]))
            except (ValueError, TypeError, Exception):
                pass

        is_cross_department_task = bool(
            task.created_by_employee_id
            and task.department
            and (task.created_by_employee.department or "").strip().casefold() != task.department.strip().casefold()
        )
        notify_destination_leads = False
        if is_cross_department_task and assignee_changed and "assigned_to" in data:
            if task.assigned_to_id:
                task.department_request_status = Task.DepartmentRequestStatus.PENDING
                notify_destination_leads = True
            else:
                task.department_request_status = Task.DepartmentRequestStatus.NOT_REQUESTED
            task.department_request_decided_by = None
            task.department_request_decided_at = None

        with transaction.atomic():
            if assignee_changed:
                open_session = task.sessions.filter(end_time__isnull=True).first()
                if open_session:
                    open_session.close()
                    task.recalc_total_time()
                if task.task_status != Task.Status.COMPLETED:
                    task.task_status = Task.Status.NOT_STARTED

                sender = request.user.instance.name if hasattr(request.user, "instance") and request.user.instance else "Management"
                assignee = task.assigned_to if task.assigned_to else task.assigned_to_admin
                if assignee and not notify_destination_leads:
                    url = task_notification_url(task, assignee)
                    try:
                        send_notification(
                            recipient=assignee,
                            title="Task Reassigned to You",
                            message=f"{sender} updated and assigned you task: '{task.task_name}' (Priority: {task.priority.capitalize()}).",
                            event_type=Notification.EventType.TASK_ASSIGNED,
                            action_url=url,
                            sender_name=sender,
                        )
                    except Exception as notif_err:
                        print(f"Failed to send task reassign notification: {notif_err}")

            # Strictly maintain same task_id and sub_task_id
            task.task_id = original_task_id
            task.sub_task_id = original_sub_task_id
            task.save()

            if requested_task_status and task.assignments.exists():
                assignment_statuses = set(TaskAssignment.Status.values)
                if requested_task_status in assignment_statuses:
                    target_assignments = [assignment] if assignment and not is_creator else list(task.assignments.all())
                    for target_assignment in target_assignments:
                        target_assignment.status = requested_task_status
                        fields = ["status"]
                        if requested_task_status == TaskAssignment.Status.NOT_STARTED:
                            target_assignment.task_sheet_link = ""
                            target_assignment.employee_remarks = ""
                            target_assignment.submitted_date = None
                            target_assignment.quality_of_task = ""
                            target_assignment.rating = None
                            target_assignment.reviewer_remarks = ""
                            target_assignment.reviewed_date = None
                            target_assignment.reviewed_by_admin = None
                            target_assignment.reviewed_by_employee = None
                            fields.extend([
                                "task_sheet_link", "employee_remarks", "submitted_date",
                                "quality_of_task", "rating", "reviewer_remarks", "reviewed_date",
                                "reviewed_by_admin", "reviewed_by_employee",
                            ])
                        target_assignment.save(update_fields=fields)
                    if requested_task_status == TaskAssignment.Status.NOT_STARTED and (is_creator or assignment):
                        task.task_sheet_link = ""
                        task.employee_remarks = ""
                        task.submitted_date = None
                        task.quality_of_task = ""
                        task.rating = None
                        task.admin_remarks = ""
                        task.reviewed_date = None
                        task.reviewed_by_admin = None
                        task.reviewed_by_employee = None
                        task.save(update_fields=[
                            "task_sheet_link", "employee_remarks", "submitted_date", "quality_of_task",
                            "rating", "admin_remarks", "reviewed_date", "reviewed_by_admin", "reviewed_by_employee",
                        ])
                    task.sync_assignment_status()

            if notify_destination_leads:
                notify_department_request_created(task)

            try:
                log_activity(
                    task, request.user,
                    ActivityLog.Action.ASSIGNED if assignee_changed else ActivityLog.Action.EDITED,
                    details={
                        "task_id": task.task_id,
                        "sub_task_id": task.sub_task_id,
                        "assigned_to": task.assignee_name,
                        "priority": task.priority,
                        "due_date": str(task.due_date) if task.due_date else None,
                    }
                )
            except Exception as log_err:
                print(f"Failed to log activity: {log_err}")

        return Response(
            serialize_assignment_task(assignment) if assignment and not is_creator else TaskListSerializer(task).data,
            status=status.HTTP_200_OK,
        )
    except Exception as e:
        import traceback
        traceback.print_exc()
        return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)


@api_view(["DELETE"])
@permission_classes([IsAuthenticated])
def delete_task(request, pk):
    """Delete a task only when the authenticated user created it.

    A recurring task row is one generated occurrence of a persistent schedule.
    Deleting that row alone lets the schedule generator recreate it (or a later
    occurrence), so deleting a recurring task removes its schedule and all of
    its generated occurrences in the same transaction.
    """
    task = get_object_or_404(Task, pk=pk)
    actor_kind, actor = _current_task_actor(request)
    is_creator = bool(actor) and (
        (actor_kind == "admin" and task.created_by_admin_id == actor.id)
        or (actor_kind == "employee" and task.created_by_employee_id == actor.id)
    )
    if not is_creator:
        return Response(
            {"detail": "Only the person who created this task can delete it."},
            status=status.HTTP_403_FORBIDDEN,
        )

    with transaction.atomic():
        if task.recurring_source_id:
            definition = task.recurring_source
            definition.generated_tasks.all().delete()
            definition.delete()
        else:
            task.delete()
    return Response(status=status.HTTP_204_NO_CONTENT)


DISALLOWED_VIDEO_EXTENSIONS = {
    ".mp4", ".mov", ".avi", ".mkv", ".wmv", ".flv", ".webm", ".m4v", ".3gp"
}

@api_view(["POST", "GET"])
@permission_classes([IsAuthenticated])
@parser_classes([MultiPartParser, FormParser])
def task_attachments_view(request, pk):
    """POST/GET /api/tasks/<int:pk>/attachments/"""
    task = get_object_or_404(Task, pk=pk)
    if request.method == "POST":
        if task.task_status == Task.Status.COMPLETED:
            return Response({"detail": "Attachments cannot be changed after a task is completed."}, status=status.HTTP_409_CONFLICT)
        kind, actor = _current_task_actor(request)
        attachment_kwargs = {"uploaded_by": actor} if kind == "employee" else {"uploaded_by_admin": actor}
        files = request.FILES.getlist("attachments") or request.FILES.getlist("file") or request.FILES.getlist("attachment")
        if not files:
            return Response({"detail": "No file was uploaded."}, status=status.HTTP_400_BAD_REQUEST)

        import os
        import datetime
        from django.conf import settings
        from django.core.files.storage import FileSystemStorage
        from django.core.files.base import ContentFile
        from django.utils import timezone

        # Reject video uploads
        for f in files:
            ext = os.path.splitext(f.name)[1].lower()
            if ext in DISALLOWED_VIDEO_EXTENSIONS:
                return Response(
                    {"detail": f"Videos are not allowed ('{f.name}'). Only images, docx, ppt, pdf, and excel files are supported."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        local_fs = FileSystemStorage(location=settings.MEDIA_ROOT, base_url=settings.MEDIA_URL)
        created = []
        creation_meta_list = list(task.task_creation_attachments or [])
        try:
            for f in files:
                clean_name = os.path.basename(getattr(f, "name", "attachment"))
                now = datetime.datetime.now()

                # Read raw file bytes safely first
                if hasattr(f, "seek"):
                    try:
                        f.seek(0)
                    except Exception:
                        pass
                file_bytes = f.read()

                att = None
                # If S3 is enabled, attempt S3 save, but gracefully fallback if network/boto3 fails
                if getattr(settings, "USE_S3_STORAGE", False):
                    try:
                        cf_s3 = ContentFile(file_bytes, name=clean_name)
                        att = TaskAttachment.objects.create(task=task, file=cf_s3, is_creation_attachment=True, **attachment_kwargs)
                    except Exception as s3_err:
                        import logging
                        logging.getLogger(__name__).warning("S3 attachment save failed (%s); falling back to local storage.", s3_err)
                        att = None

                if att is None:
                    # Save locally in MEDIA_ROOT
                    subpath = f"task_attachments/{now.strftime('%Y/%m')}/{clean_name}"
                    cf_local = ContentFile(file_bytes, name=clean_name)
                    saved_rel_path = local_fs.save(subpath, cf_local)
                    att = TaskAttachment(task=task, is_creation_attachment=True, **attachment_kwargs)
                    att.file.name = saved_rel_path
                    att.file._committed = True
                    att.save()

                created.append(att)

                # Determine usable file url
                file_url = ""
                try:
                    local_path = os.path.join(settings.MEDIA_ROOT, att.file.name)
                    if os.path.exists(local_path):
                        file_url = f"{settings.MEDIA_URL}{att.file.name}"
                    else:
                        file_url = att.file.url
                except Exception:
                    file_url = f"{settings.MEDIA_URL}{att.file.name}"

                uploaded_at_iso = att.uploaded_at.isoformat() if att.uploaded_at else timezone.now().isoformat()
                creation_meta_list.append({
                    "id": att.id,
                    "name": clean_name,
                    "file": file_url,
                    "size": len(file_bytes) or getattr(f, "size", 0),
                    "uploaded_at": uploaded_at_iso,
                })
        except Exception as upload_err:
            import logging
            logging.getLogger(__name__).error("Attachment save failed: %s", upload_err)
            return Response({"detail": f"Failed to upload attachment: {str(upload_err)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        with transaction.atomic():
            task = Task.objects.select_for_update().get(pk=pk)
            existing_meta = list(task.task_creation_attachments or [])
            existing_ids = {m.get("id") for m in existing_meta if isinstance(m, dict)}
            for m in creation_meta_list:
                if m.get("id") not in existing_ids:
                    existing_meta.append(m)
                    existing_ids.add(m.get("id"))
            task.task_creation_attachments = existing_meta
            task.save(update_fields=["task_creation_attachments"])

        return Response(TaskAttachmentSerializer(task.attachments.all(), many=True).data, status=status.HTTP_201_CREATED)
    return Response(TaskAttachmentSerializer(task.attachments.all(), many=True).data)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def download_task_attachment(request, pk, att_id):
    """GET /api/tasks/<int:pk>/attachments/<int:att_id>/download/"""
    from django.http import FileResponse, Http404
    import os
    import mimetypes
    from django.conf import settings

    att = get_object_or_404(TaskAttachment, pk=att_id, task_id=pk)
    if not att.file:
        raise Http404("File not found")

    clean_name = os.path.basename(att.file.name)
    content_type, _ = mimetypes.guess_type(clean_name)
    content_type = content_type or "application/octet-stream"

    local_path = os.path.join(settings.MEDIA_ROOT, att.file.name)
    if os.path.exists(local_path):
        return FileResponse(open(local_path, "rb"), as_attachment=True, filename=clean_name, content_type=content_type)
    else:
        try:
            return FileResponse(att.file.open("rb"), as_attachment=True, filename=clean_name, content_type=content_type)
        except Exception:
            from django.shortcuts import redirect
            return redirect(att.file.url)


@api_view(["POST", "GET"])
@permission_classes([IsAuthenticated])
def task_comments_view(request, pk):
    """POST/GET /api/tasks/<int:pk>/comments/"""
    task = get_object_or_404(Task, pk=pk)
    actor_kind, actor = _current_task_actor(request)
    can_view_comments = _is_admin(request) or (
        actor_kind == "employee" and (
            task.assigned_to_id == actor.id or task.created_by_employee_id == actor.id or task.assigned_by_employee_id == actor.id
            or (_is_tl(request) and task.assigned_to_id and task.assigned_to.belong_to_tl_id == actor.id)
        )
    ) or (
        actor_kind == "admin" and (
            task.assigned_to_admin_id == actor.id or task.created_by_admin_id == actor.id or task.assigned_by_admin_id == actor.id
        )
    )
    if not can_view_comments:
        return Response({"detail": "You do not have permission to view or comment on this task."}, status=status.HTTP_403_FORBIDDEN)
    if request.method == "POST":
        comment_text = str(request.data.get("comment") or "").strip()
        if not comment_text:
            return Response({"detail": "Comment cannot be empty."}, status=status.HTTP_400_BAD_REQUEST)
        log_activity(task, request.user, "comment", details={"comment": comment_text})

        assignee = task.assigned_to or task.assigned_to_admin
        reporter = task.assigned_by_employee or task.assigned_by_admin
        if not reporter:
            reporter = task.created_by_employee or task.created_by_admin

        recipient = None
        team_context = False
        if actor_kind == "employee" and task.assigned_to_id == actor.id:
            recipient = reporter
            team_context = bool(
                recipient
                and isinstance(recipient, Employee)
                and (recipient.role or "").strip().lower() in {"tl", "team lead"}
                and (
                    (task.assigned_to_id and task.assigned_to.belong_to_tl_id == recipient.id)
                    or (task.assigned_to_id is None and task.created_by_employee_id == recipient.id)
                )
            )
        elif actor_kind == "admin" and task.assigned_to_admin_id == actor.id:
            recipient = reporter
        else:
            # Reporter, reviewer, or another authorized manager commented:
            # send the update to the task's assignee.
            recipient = assignee

        is_same_actor = (
            recipient is not None
            and ((actor_kind == "employee" and isinstance(recipient, Employee) and recipient.id == actor.id)
                 or (actor_kind == "admin" and isinstance(recipient, Admin) and recipient.id == actor.id))
        )
        if recipient and not is_same_actor:
            sender_name = getattr(actor, "name", "A teammate")
            send_notification(
                recipient=recipient,
                title="New comment on task",
                message=f"{sender_name} commented on '{task.task_name}': {comment_text[:180]}",
                event_type=Notification.EventType.GENERAL,
                action_url=task_notification_url(task, recipient, team_context=team_context),
                sender_name=sender_name,
            )

    logs = ActivityLog.objects.filter(task=task).order_by("-created_at")
    comments = []
    for l in logs:
        text = l.details.get("comment", "") if isinstance(l.details, dict) else ""
        if text or l.action == "comment":
            comments.append({
                "id": l.id,
                "actor": l.actor_name,
                "text": text,
                "created_at": l.created_at.isoformat(),
            })
    return Response(comments)
