# Review Flow
# Admin/TL review queue and decisions.
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from .utils import _is_admin, _current_employee, _can_review_task, _is_tl, task_list_queryset
from rest_framework import status
from django.shortcuts import get_object_or_404
from django.db import transaction
from django.db.models import Q
from ..activity import ActivityLog, log_activity
from django.utils import timezone
from ..models import Task, TaskAssignment, Notification
from ..notification_utils import send_notification, task_notification_url
from ..serializers import ( TaskListSerializer, ReviewApproveSerializer, ReviewReworkSerializer, serialize_assignment_task )


READY_ASSIGNMENT_STATES = {TaskAssignment.Status.SUBMITTED, TaskAssignment.Status.RESUBMITTED, TaskAssignment.Status.COMPLETED}


def _assignment_review_rows(tasks):
    rows = []
    for task in tasks:
        assignments = list(task.assignments.all())
        if assignments:
            # Keep the shared task hidden until every person is ready. A rework
            # request therefore removes all its rows from the review queue.
            if all(item.status in READY_ASSIGNMENT_STATES for item in assignments):
                rows.extend(serialize_assignment_task(item) for item in assignments if item.status in {TaskAssignment.Status.SUBMITTED, TaskAssignment.Status.RESUBMITTED})
        elif task.task_status in (Task.Status.SUBMITTED, Task.Status.RESUBMITTED):
            rows.append(TaskListSerializer(task).data)
    return rows


def _requested_assignment(task, request):
    raw_id = request.data.get("assignment_id")
    if raw_id in (None, ""):
        return None
    try:
        return task.assignments.get(pk=int(raw_id))
    except (TypeError, ValueError, TaskAssignment.DoesNotExist):
        return False


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_review_tasks(request):
    """
    GET /api/tasks/review_tasks/
    Admin-only. Shows every task waiting on a review decision.
    """
    if not _is_admin(request) and _current_employee(request) is None:
        return Response({"detail": "Only admins and employees can view the review queue."}, status=status.HTTP_403_FORBIDDEN)

    tasks = task_list_queryset().filter(
        Q(task_status__in=[Task.Status.SUBMITTED, Task.Status.RESUBMITTED])
        | Q(assignments__status__in=[TaskAssignment.Status.SUBMITTED, TaskAssignment.Status.RESUBMITTED])
    , inter_team_workflow__isnull=True).distinct().prefetch_related("assignments").order_by("id")
    rows = _assignment_review_rows(tasks)
    interteam = task_list_queryset().filter(
        inter_team_workflow__status="submitted",
        task_status__in=[Task.Status.SUBMITTED, Task.Status.RESUBMITTED],
    )
    if not _is_admin(request):
        employee = _current_employee(request)
        interteam = interteam.filter(inter_team_workflow__created_by_employee=employee)
    rows.extend(TaskListSerializer(interteam.order_by("inter_team_workflow_id", "inter_team_sequence"), many=True).data)
    return Response(rows)

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_tl_review_tasks(request):
    """Deprecated: TL concept removed."""
    return Response([])

@api_view(["POST"])
@permission_classes([IsAuthenticated])
def start_review(request, pk):
    """
    POST /api/tasks/<id>/review/start/
    Compatibility endpoint for opening the review UI. Review does not change task status.
    """
    task = get_object_or_404(Task, pk=pk)
    assignment = _requested_assignment(task, request)
    if assignment is False:
        return Response({"detail": "Invalid task assignment."}, status=status.HTTP_404_NOT_FOUND)
    if not _can_review_task(request, task, assignment):
        return Response({"detail": "You can't review this task."}, status=status.HTTP_403_FORBIDDEN)
    if assignment:
        if assignment.status not in (TaskAssignment.Status.SUBMITTED, TaskAssignment.Status.RESUBMITTED):
            return Response({"detail": "This assignee's work is not waiting for review."}, status=status.HTTP_400_BAD_REQUEST)
    elif task.assignments.exists() or task.task_status not in (Task.Status.SUBMITTED, Task.Status.RESUBMITTED):
        return Response(
            {"detail": "Only submitted or resubmitted tasks can be reviewed."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if task.inter_team_workflow_id and task.inter_team_workflow.status != "submitted":
        return Response({"detail": "The workflow is not ready for review until every series is submitted."}, status=status.HTTP_409_CONFLICT)

    return Response(serialize_assignment_task(assignment) if assignment else TaskListSerializer(task).data)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def approve_task(request, pk):
    task = get_object_or_404(Task, pk=pk)
    assignment = _requested_assignment(task, request)
    if assignment is False:
        return Response({"detail": "Invalid task assignment."}, status=status.HTTP_404_NOT_FOUND)
    if not _can_review_task(request, task, assignment):
        return Response({"detail": "You can't review this task."}, status=status.HTTP_403_FORBIDDEN)
    if assignment:
        if assignment.status not in (TaskAssignment.Status.SUBMITTED, TaskAssignment.Status.RESUBMITTED):
            return Response({"detail": "This assignee's work is not waiting for review."}, status=status.HTTP_400_BAD_REQUEST)
    elif task.assignments.exists() or task.task_status not in (Task.Status.SUBMITTED, Task.Status.RESUBMITTED):
        return Response(
            {"detail": "Only submitted or resubmitted tasks can be approved."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if task.inter_team_workflow_id and task.inter_team_workflow.status != "submitted":
        return Response({"detail": "The workflow is not ready for review until every series is submitted."}, status=status.HTTP_409_CONFLICT)

    serializer = ReviewApproveSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)

    with transaction.atomic():
        previous_status = assignment.status if assignment else task.task_status
        if assignment:
            assignment.quality_of_task = serializer.validated_data["quality_of_task"]
            assignment.rating = serializer.validated_data["rating"]
            assignment.reviewer_remarks = serializer.validated_data["admin_remarks"]
            assignment.reviewed_date = timezone.now()
            assignment.reviewed_by_admin = request.user.instance if _is_admin(request) else None
            assignment.reviewed_by_employee = None if _is_admin(request) else _current_employee(request)
            assignment.status = TaskAssignment.Status.COMPLETED
            assignment.save(update_fields=[
                "quality_of_task", "rating", "reviewer_remarks", "reviewed_date",
                "reviewed_by_admin", "reviewed_by_employee", "status",
            ])
            task.sync_assignment_status()
        else:
            task.quality_of_task = serializer.validated_data["quality_of_task"]
            task.rating = serializer.validated_data["rating"]
            task.admin_remarks = serializer.validated_data["admin_remarks"]
            task.reviewed_date = timezone.now()
            task.task_status = Task.Status.COMPLETED
        
            task.reviewed_by_admin = request.user.instance if _is_admin(request) else None
            task.reviewed_by_employee = None if _is_admin(request) else _current_employee(request)
            
            task.save(update_fields=[
            "quality_of_task", "rating", "admin_remarks", "reviewed_date", "task_status",
            "reviewed_by_admin", "reviewed_by_employee",   # ← add these
            ])

        if task.inter_team_workflow_id:
            from ..interteam import step_approved
            step_approved(task)

        log_activity(
            task, request.user, ActivityLog.Action.APPROVED,
            from_status=previous_status, to_status="completed",
            details={
                "quality": assignment.quality_of_task if assignment else task.quality_of_task,
                "rating": assignment.rating if assignment else task.rating,
                "remarks": assignment.reviewer_remarks if assignment else task.admin_remarks,
                "assignment_id": assignment.id if assignment else None,
            },
        )

        # Notify assignee that task was approved
        reviewer_name = request.user.instance.name if hasattr(request.user, "instance") and request.user.instance else "Reviewer"
        assignee = (assignment.employee or assignment.admin) if assignment else (task.assigned_to if task.assigned_to else task.assigned_to_admin)
        url = task_notification_url(task, assignee, tab="completed")
        send_notification(
            recipient=assignee,
            title="Task Reviewed and Completed",
            message=f"Your task '{task.task_name}' was approved by {reviewer_name} with rating {(assignment.rating if assignment else task.rating)}/5.",
            event_type=Notification.EventType.TASK_APPROVED,
            action_url=url,
            sender_name=reviewer_name,
        )

    return Response(serialize_assignment_task(assignment) if assignment else TaskListSerializer(task).data)

@api_view(["POST"])
@permission_classes([IsAuthenticated])
def request_rework(request, pk):
    task = get_object_or_404(Task, pk=pk)
    assignment = _requested_assignment(task, request)
    if assignment is False:
        return Response({"detail": "Invalid task assignment."}, status=status.HTTP_404_NOT_FOUND)
    if not _can_review_task(request, task, assignment):
        return Response({"detail": "You can't review this task."}, status=status.HTTP_403_FORBIDDEN)
    if assignment:
        if assignment.status not in (TaskAssignment.Status.SUBMITTED, TaskAssignment.Status.RESUBMITTED):
            return Response({"detail": "This assignee's work is not waiting for review."}, status=status.HTTP_400_BAD_REQUEST)
    elif task.assignments.exists() or task.task_status not in (Task.Status.SUBMITTED, Task.Status.RESUBMITTED):
        return Response(
            {"detail": "Only submitted or resubmitted tasks can be sent for rework."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if task.inter_team_workflow_id and task.inter_team_workflow.status != "submitted":
        return Response({"detail": "The workflow is not ready for review until every series is submitted."}, status=status.HTTP_409_CONFLICT)

    serializer = ReviewReworkSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)

    with transaction.atomic():
        previous_status = assignment.status if assignment else task.task_status
        if assignment:
            assignment.reviewer_remarks = serializer.validated_data["admin_remarks"]
            assignment.reviewed_date = timezone.now()
            assignment.rework_count += 1
            assignment.status = TaskAssignment.Status.REWORK_NEEDED
            assignment.save(update_fields=["reviewer_remarks", "reviewed_date", "rework_count", "status"])
            task.sync_assignment_status()
        else:
            task.admin_remarks = serializer.validated_data["admin_remarks"]
            task.reviewed_date = timezone.now()
            task.rework_count = task.rework_count + 1
            task.task_status = Task.Status.REWORK_NEEDED
            task.save(update_fields=["admin_remarks", "reviewed_date", "rework_count", "task_status"])

        if task.inter_team_workflow_id:
            from ..interteam import step_sent_to_rework
            step_sent_to_rework(task)

        log_activity(
            task, request.user, ActivityLog.Action.REWORK_REQUESTED,
            from_status=previous_status, to_status="rework_needed",
            details={
                "admin_remarks": assignment.reviewer_remarks if assignment else task.admin_remarks,
                "rework_count": assignment.rework_count if assignment else task.rework_count,
                "assignment_id": assignment.id if assignment else None,
            },
        )

        # Notify assignee that rework is requested
        reviewer_name = request.user.instance.name if hasattr(request.user, "instance") and request.user.instance else "Reviewer"
        assignee = (assignment.employee or assignment.admin) if assignment else (task.assigned_to if task.assigned_to else task.assigned_to_admin)
        url = task_notification_url(task, assignee, tab="list")
        send_notification(
            recipient=assignee,
            title="Task Moved to Rework",
            message=f"Task '{task.task_name}' was moved to Rework by {reviewer_name} and assigned back to you. Reason: {(assignment.reviewer_remarks if assignment else task.admin_remarks) or 'Revision needed.'}",
            event_type=Notification.EventType.TASK_REWORK,
            action_url=url,
            sender_name=reviewer_name,
        )

    return Response(serialize_assignment_task(assignment) if assignment else TaskListSerializer(task).data)

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_rework_tasks(request):
    """
    GET /api/tasks/rework_tasks/
    Admin-only. Every task that has EVER been sent back for rework
    (rework_count > 0), regardless of current status — unlike the
    Review Queue (get_review_tasks), which only shows tasks currently
    sitting in submitted/resubmitted, this stays populated
    as the task moves through rework_needed -> in_progress -> paused ->
    resubmitted -> completed, so admin never loses
    visibility on a task once it's been reworked.
    """
    if not _is_admin(request):
        return Response({"detail": "Admin only."}, status=status.HTTP_403_FORBIDDEN)

    tasks = task_list_queryset().filter(rework_count__gt=0).order_by("-reviewed_date")

    return Response(TaskListSerializer(tasks, many=True).data)
