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
from ..models import Task, Notification
from ..notification_utils import send_notification, task_notification_url
from ..serializers import ( TaskListSerializer, ReviewApproveSerializer, ReviewReworkSerializer )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_review_tasks(request):
    """
    GET /api/tasks/review_tasks/
    Admin-only. Shows every task waiting on a review decision.
    """
    if not _is_admin(request):
        return Response({"detail": "Only admins can view the review queue."}, status=status.HTTP_403_FORBIDDEN)

    tasks = task_list_queryset().filter(
        task_status__in=[Task.Status.SUBMITTED, Task.Status.RESUBMITTED],
    )
    
    return Response(TaskListSerializer(tasks, many=True).data)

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
    if not _can_review_task(request, task):
        return Response({"detail": "You can't review this task."}, status=status.HTTP_403_FORBIDDEN)

    if task.task_status not in (Task.Status.SUBMITTED, Task.Status.RESUBMITTED):
        return Response(
            {"detail": "Only submitted or resubmitted tasks can be reviewed."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    return Response(TaskListSerializer(task).data)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def approve_task(request, pk):
    task = get_object_or_404(Task, pk=pk)
    if not _can_review_task(request, task):
        return Response({"detail": "You can't review this task."}, status=status.HTTP_403_FORBIDDEN)

    if task.task_status not in (Task.Status.SUBMITTED, Task.Status.RESUBMITTED):
        return Response(
            {"detail": "Only submitted or resubmitted tasks can be approved."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    serializer = ReviewApproveSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)

    with transaction.atomic():
        previous_status = task.task_status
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

        log_activity(
            task, request.user, ActivityLog.Action.APPROVED,
            from_status=previous_status, to_status="completed",
            details={"quality": task.quality_of_task, "rating": task.rating, "remarks": task.admin_remarks},
        )

        # Notify assignee that task was approved
        reviewer_name = request.user.instance.name if hasattr(request.user, "instance") and request.user.instance else "Reviewer"
        assignee = task.assigned_to if task.assigned_to else task.assigned_to_admin
        url = task_notification_url(task, assignee, tab="completed")
        send_notification(
            recipient=assignee,
            title="Task Reviewed and Completed",
            message=f"Your task '{task.task_name}' was approved by {reviewer_name} with rating {task.rating}/5.",
            event_type=Notification.EventType.TASK_APPROVED,
            action_url=url,
            sender_name=reviewer_name,
        )

    return Response(TaskListSerializer(task).data)

@api_view(["POST"])
@permission_classes([IsAuthenticated])
def request_rework(request, pk):
    task = get_object_or_404(Task, pk=pk)
    if not _can_review_task(request, task):
        return Response({"detail": "You can't review this task."}, status=status.HTTP_403_FORBIDDEN)

    if task.task_status not in (Task.Status.SUBMITTED, Task.Status.RESUBMITTED):
        return Response(
            {"detail": "Only submitted or resubmitted tasks can be sent for rework."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    serializer = ReviewReworkSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)

    with transaction.atomic():
        previous_status = task.task_status
        task.admin_remarks = serializer.validated_data["admin_remarks"]
        task.reviewed_date = timezone.now()
        task.rework_count = task.rework_count + 1
        task.task_status = Task.Status.REWORK_NEEDED
        task.save(update_fields=["admin_remarks", "reviewed_date", "rework_count", "task_status"])

        log_activity(
            task, request.user, ActivityLog.Action.REWORK_REQUESTED,
            from_status=previous_status, to_status="rework_needed",
            details={"admin_remarks": task.admin_remarks, "rework_count": task.rework_count},
        )

        # Notify assignee that rework is requested
        reviewer_name = request.user.instance.name if hasattr(request.user, "instance") and request.user.instance else "Reviewer"
        assignee = task.assigned_to if task.assigned_to else task.assigned_to_admin
        url = task_notification_url(task, assignee, tab="list")
        send_notification(
            recipient=assignee,
            title="Task Moved to Rework",
            message=f"Task '{task.task_name}' was moved to Rework by {reviewer_name} and assigned back to you. Reason: {task.admin_remarks or 'Revision needed.'}",
            event_type=Notification.EventType.TASK_REWORK,
            action_url=url,
            sender_name=reviewer_name,
        )

    return Response(TaskListSerializer(task).data)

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
