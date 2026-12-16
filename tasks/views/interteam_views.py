from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import F, Q
from django.utils.dateparse import parse_date, parse_time
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from accounts.models import Admin, Employee
from ..models import InterTeamWorkflow, Notification, Task
from ..notification_utils import route_pending_department_requests, send_notification, task_notification_url
from ..serializers import TaskListSerializer
from .utils import _current_employee, _is_admin, _is_tl, task_list_queryset


def _creator_filters(workflow, actor, is_admin):
    return workflow.created_by_admin_id == actor.id if is_admin else workflow.created_by_employee_id == actor.id


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def create_interteam_workflow(request):
    """Create a parent workflow and its ordered Task steps atomically."""
    is_admin = _is_admin(request)
    creator = request.user.instance if is_admin or getattr(request.user, "role", None) == "employee" else None
    if creator is None or (not is_admin and not _is_tl(request)):
        return Response({"detail": "Only admins or team leads can create inter-team workflows."}, status=status.HTTP_403_FORBIDDEN)

    project_name = str(request.data.get("project_name") or "").strip()
    department = str(request.data.get("department") or "").strip()
    workspace_scope = str(request.data.get("workspace_scope") or "mine").strip().lower()
    current_employee = _current_employee(request)
    series = request.data.get("series")
    if not project_name:
        return Response({"detail": "Project name is required."}, status=status.HTTP_400_BAD_REQUEST)
    if not department:
        return Response({"detail": "Department is required."}, status=status.HTTP_400_BAD_REQUEST)
    if not isinstance(series, list) or not 1 <= len(series) <= 20:
        return Response({"detail": "Provide between 1 and 20 series."}, status=status.HTTP_400_BAD_REQUEST)

    normalized = []
    for index, item in enumerate(series, 1):
        if not isinstance(item, dict):
            return Response({"detail": f"Series {index} must be an object."}, status=status.HTTP_400_BAD_REQUEST)
        task_name = str(item.get("task_name") or "").strip()
        try:
            assignee_id = int(item.get("assigned_to"))
            assignee = Employee.objects.get(pk=assignee_id, is_active=True)
        except (TypeError, ValueError, Employee.DoesNotExist):
            return Response({"detail": f"Select an active employee for series {index}."}, status=status.HTTP_400_BAD_REQUEST)
        if not task_name:
            return Response({"detail": f"Task name is required for series {index}."}, status=status.HTTP_400_BAD_REQUEST)
        if not is_admin:
            if workspace_scope in {"team", "mine"}:
                allowed = assignee.id == current_employee.id or assignee.belong_to_tl_id == current_employee.id
                if not allowed or (current_employee.department or "").strip().casefold() != department.casefold():
                    return Response({"detail": "Team Leads can assign team workflows only to themselves or their department members."}, status=status.HTTP_403_FORBIDDEN)
            elif workspace_scope in {"department", "department_mine"}:
                if (assignee.department or "").strip().casefold() != department.casefold():
                    return Response({"detail": f"Select an assignee from {department} for series {index}."}, status=status.HTTP_403_FORBIDDEN)
            else:
                return Response({"detail": "Team Leads can create inter-team workflows from a team or department workspace."}, status=status.HTTP_403_FORBIDDEN)
        priority = str(item.get("priority") or "medium").lower()
        if priority not in Task.Priority.values:
            return Response({"detail": f"Invalid priority for series {index}."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            hours = Decimal(str(item.get("allotted_hours") or 0))
            minutes = Decimal(str(item.get("allotted_minutes") or 0))
            if hours < 0 or minutes < 0 or minutes >= 60:
                raise InvalidOperation
            allotted = (hours * 60 + minutes) / Decimal(60)
        except (InvalidOperation, TypeError, ValueError):
            return Response({"detail": f"Invalid allotted time for series {index}."}, status=status.HTTP_400_BAD_REQUEST)
        if allotted <= 0:
            return Response({"detail": f"Allotted time must be greater than zero for series {index}."}, status=status.HTTP_400_BAD_REQUEST)
        start_date_raw = item.get("start_date")
        due_date_raw = item.get("due_date")
        start_date = parse_date(start_date_raw) if start_date_raw else None
        due_date = parse_date(due_date_raw) if due_date_raw else None
        due_time_raw = item.get("due_time")
        due_time = parse_time(due_time_raw) if due_time_raw else None
        if start_date_raw and start_date is None or due_date_raw and due_date is None or due_time_raw and due_time is None:
            return Response({"detail": f"Invalid date or deadline time for series {index}."}, status=status.HTTP_400_BAD_REQUEST)
        if start_date and due_date and due_date < start_date:
            return Response({"detail": f"Due date cannot be before start date for series {index}."}, status=status.HTTP_400_BAD_REQUEST)

        reporter_admin = None
        reporter_employee = None
        reporter_key = str(item.get("reporter") or "")
        if reporter_key.startswith("admin_"):
            try:
                reporter_admin = Admin.objects.get(pk=int(reporter_key.split("_", 1)[1]), is_active=True)
            except (ValueError, Admin.DoesNotExist):
                return Response({"detail": f"Invalid reporter for series {index}."}, status=status.HTTP_400_BAD_REQUEST)
        elif reporter_key.startswith("tl_"):
            try:
                reporter_employee = Employee.objects.get(pk=int(reporter_key.split("_", 1)[1]), is_active=True)
            except (ValueError, Employee.DoesNotExist):
                return Response({"detail": f"Invalid reporter for series {index}."}, status=status.HTTP_400_BAD_REQUEST)
        elif reporter_key:
            return Response({"detail": f"Invalid reporter for series {index}."}, status=status.HTTP_400_BAD_REQUEST)
        if not reporter_admin and not reporter_employee:
            reporter_admin = creator if is_admin else None
            reporter_employee = creator if not is_admin else None

        normalized.append({
            "item": item, "assignee": assignee, "task_name": task_name,
            "priority": priority, "allotted": allotted,
            "start_date": start_date, "due_date": due_date, "due_time": due_time,
            "reporter_admin": reporter_admin, "reporter_employee": reporter_employee,
        })

    with transaction.atomic():
        first_requires_approval = bool(
            not is_admin
            and normalized[0]["assignee"].department.strip().casefold() != (creator.department or "").strip().casefold()
        )
        workflow = InterTeamWorkflow.objects.create(
            project_name=project_name, department=department,
            created_by_admin=creator if is_admin else None,
            created_by_employee=creator if not is_admin else None,
            total_steps=len(normalized), current_step=1,
            status=InterTeamWorkflow.Status.WAITING_APPROVAL if first_requires_approval else InterTeamWorkflow.Status.IN_PROGRESS,
        )
        tasks = []
        for sequence, values in enumerate(normalized, 1):
            item = values["item"]
            task = Task.objects.create(
                inter_team_workflow=workflow,
                inter_team_sequence=sequence,
                inter_team_is_active=(sequence == 1 and not (
                    not is_admin
                    and values["assignee"].department.strip().casefold() != (creator.department or "").strip().casefold()
                )),
                task_name=values["task_name"],
                task_details=str(item.get("task_details") or "").strip(),
                project_name=project_name,
                department=department,
                assigned_to=values["assignee"],
                assigned_by_admin=values["reporter_admin"],
                assigned_by_employee=values["reporter_employee"],
                created_by_admin=creator if is_admin else None,
                created_by_employee=creator if not is_admin else None,
                priority=values["priority"],
                allotted_time=values["allotted"],
                start_date=values["start_date"],
                due_date=values["due_date"],
                due_time=values["due_time"],
                task_status=Task.Status.NOT_STARTED,
                department_request_status=(
                    Task.DepartmentRequestStatus.PENDING
                    if not is_admin and values["assignee"].department.strip().casefold() != (creator.department or "").strip().casefold()
                    else Task.DepartmentRequestStatus.NOT_REQUESTED
                ),
            )
            task.task_id = f"{workflow.workflow_id}-S{sequence}"
            task.sub_task_id = f"IT-{sequence}"
            task.save(update_fields=["task_id", "sub_task_id"])
            tasks.append(task)

        from ..notification_utils import notify_department_request_created
        for task in tasks:
            if task.department_request_status == Task.DepartmentRequestStatus.PENDING:
                notify_department_request_created(task)
        first = tasks[0]
        if first.inter_team_is_active:
            send_notification(
                recipient=first.assigned_to,
                title="Inter-Team Task Assigned",
                message=f"Series 1 of {workflow.workflow_id} ({project_name}) is ready: {first.task_name}.",
                event_type=Notification.EventType.TASK_ASSIGNED,
                action_url=task_notification_url(first, first.assigned_to, tab="list"),
                sender_name=creator.name,
            )
    return Response({
        "inter_team_task_id": workflow.workflow_id,
        "project_name": project_name,
        "total_steps": workflow.total_steps,
        "steps": TaskListSerializer(tasks, many=True).data,
    }, status=status.HTTP_201_CREATED)


def get_interteam_tasks_response(request):
    """Return Inter-Team series for personal, team, creator, or request views."""
    bucket = request.query_params.get("bucket", "active").strip().lower()
    scope = request.query_params.get("scope", "mine").strip().lower()
    department = request.query_params.get("department", "").strip()
    project_name = request.query_params.get("project_name", "").strip()
    is_admin = _is_admin(request)
    actor = request.user.instance if is_admin or getattr(request.user, "role", None) == "employee" else None
    if actor is None:
        return Response([])

    workflows = InterTeamWorkflow.objects.all()
    if is_admin and department:
        workflows = workflows.filter(department__iexact=department)
    if is_admin and scope == "department_requests":
        workflows = workflows.filter(
            steps__department_request_status=Task.DepartmentRequestStatus.PENDING,
            steps__assigned_to__isnull=False,
            steps__created_by_employee__isnull=False,
        ).exclude(steps__created_by_employee__department__iexact=F("steps__department")).distinct()
    if project_name:
        workflows = workflows.filter(project_name=project_name)

    team_member_ids = []
    if not is_admin:
        employee = _current_employee(request)
        if scope == "department_requests":
            if not _is_tl(request):
                return Response({"detail": "Team Lead access is required."}, status=status.HTTP_403_FORBIDDEN)
            if department.casefold() != (employee.department or "").strip().casefold():
                return Response({"detail": "You can only view requests for your department."}, status=status.HTTP_403_FORBIDDEN)
            request_status = request.query_params.get("request_status", "pending").strip().lower()
            if request_status == "pending":
                route_pending_department_requests(employee.department)
                workflows = workflows.filter(
                    steps__department_request_status=Task.DepartmentRequestStatus.PENDING,
                    steps__department_request_recipient=employee,
                ).distinct()
            elif request_status == "rejected":
                workflows = workflows.filter(
                    created_by_employee=employee,
                    steps__department_request_status=Task.DepartmentRequestStatus.REJECTED,
                ).distinct()
            else:
                return Response({"detail": "Request status must be pending or rejected."}, status=status.HTTP_400_BAD_REQUEST)
        elif scope == "department_mine":
            if not _is_tl(request) or not department:
                return Response({"detail": "Team Lead access and a department are required."}, status=status.HTTP_403_FORBIDDEN)
            workflows = workflows.filter(department__iexact=department, created_by_employee=employee)
            if bucket in {"approved_requests", "rejected_requests"}:
                expected = Task.DepartmentRequestStatus.APPROVED if bucket == "approved_requests" else Task.DepartmentRequestStatus.REJECTED
                workflows = workflows.filter(steps__department_request_status=expected).distinct()
        elif scope == "team":
            if not _is_tl(request):
                return Response({"detail": "Team Lead access is required."}, status=status.HTTP_403_FORBIDDEN)
            team_member_ids = list(employee.team_members.filter(is_active=True).values_list("id", flat=True))
            team_member_ids.append(employee.id)
            workflows = workflows.filter(steps__assigned_to_id__in=team_member_ids).distinct()
        else:
            mine_steps = {"steps__assigned_to": employee}
            if bucket not in {"submitted", "completed"}:
                mine_steps["steps__inter_team_is_active"] = True
            workflows = workflows.filter(**mine_steps).distinct()

    if bucket == "review":
        workflows = workflows.filter(status=InterTeamWorkflow.Status.SUBMITTED)
    elif bucket == "completed" and (is_admin or scope in {"department_mine", "department_requests"}):
        workflows = workflows.filter(status=InterTeamWorkflow.Status.COMPLETED)
    elif bucket == "completed" and scope == "team" and not is_admin:
        # A TL who created the workflow sees it in Completed only after every
        # series has been approved. Other team workflows retain per-assignee
        # completed visibility in the team's view.
        workflows = workflows.filter(
            Q(created_by_employee=actor, status=InterTeamWorkflow.Status.COMPLETED)
            | ~Q(created_by_employee=actor)
        )
    elif bucket == "submitted":
        workflows = workflows.filter(steps__task_status__in=[Task.Status.SUBMITTED, Task.Status.RESUBMITTED]).distinct()
    elif bucket == "completed":
        workflows = workflows.filter(steps__task_status=Task.Status.COMPLETED).distinct()
    elif scope not in {"department_mine", "department_requests"}:
        workflows = workflows.exclude(status__in=[
            InterTeamWorkflow.Status.SUBMITTED,
            InterTeamWorkflow.Status.COMPLETED,
            InterTeamWorkflow.Status.REJECTED,
        ])

    step_filter = {}
    if scope == "department_requests":
        request_status = request.query_params.get("request_status", "pending").strip().lower()
        step_filter["department_request_status"] = (
            Task.DepartmentRequestStatus.PENDING if request_status == "pending"
            else Task.DepartmentRequestStatus.REJECTED
        )
        if request_status == "pending" and not is_admin:
            step_filter["department_request_recipient"] = actor
    elif bucket in {"approved_requests", "rejected_requests"}:
        step_filter["department_request_status"] = (
            Task.DepartmentRequestStatus.APPROVED if bucket == "approved_requests"
            else Task.DepartmentRequestStatus.REJECTED
        )
    elif bucket in {"review", "submitted"}:
        step_filter["task_status__in"] = [Task.Status.SUBMITTED, Task.Status.RESUBMITTED]
    elif bucket == "completed":
        step_filter["task_status"] = Task.Status.COMPLETED
    elif scope == "team" and not is_admin:
        step_filter["assigned_to_id__in"] = team_member_ids
    elif scope not in {"department_mine", "department_requests"} and not is_admin:
        step_filter["assigned_to"] = actor
        if bucket not in {"submitted", "completed"}:
            step_filter["inter_team_is_active"] = True

    if scope == "team" and not is_admin and bucket in {"review", "submitted", "completed"}:
        step_filter["assigned_to_id__in"] = team_member_ids
    elif bucket in {"submitted", "completed"} and not is_admin and scope != "department_mine":
        step_filter["assigned_to"] = actor

    tasks = task_list_queryset().filter(inter_team_workflow__in=workflows, **step_filter)
    tasks = tasks.order_by("inter_team_workflow_id", "inter_team_sequence")
    return Response(TaskListSerializer(tasks, many=True).data)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_interteam_tasks(request):
    return get_interteam_tasks_response(request)
