# tasks/views/task_request_views.py
import datetime
import json
import logging
import mimetypes
import os

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.db.models import Q
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, parser_classes, permission_classes
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from accounts.models import Admin, Employee
from ..models import Notification, Task, TaskRequest, TaskRequestAttachment, TaskRequestRound
from ..notification_utils import send_notification
from ..serializers import TaskListSerializer, TaskRequestSerializer
from .utils import _current_task_actor, _is_admin, _is_tl

logger = logging.getLogger(__name__)


def _format_employee_display_role(emp):
    role_raw = (emp.role or "").strip()
    if role_raw.lower() in {"tl", "team lead"}:
        return f"TL-{emp.team_lead_slot}" if emp.team_lead_slot else "TL"
    return role_raw or "Employee"


def _task_request_notification_url(task, recipient, subtab="receive"):
    if isinstance(recipient, Admin):
        return f"/admin/task_workspace?tab=list&task={task.pk}&activity=request&request_subtab={subtab}"
    if isinstance(recipient, Employee):
        base_route = "/employee/recurring_tasks" if task.recurring_source_id else "/employee/normal_tasks"
        return f"{base_route}?tab=list&task={task.pk}&activity=request&request_subtab={subtab}"
    return ""


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def task_request_inbox(request):
    """List requests sent or received by the signed-in employee/admin."""
    actor_kind, actor = _current_task_actor(request)
    if not actor:
        return Response({"detail": "A valid employee or admin session is required."}, status=status.HTTP_403_FORBIDDEN)

    direction = (request.query_params.get("direction") or "received").strip().lower()
    bucket = (request.query_params.get("bucket") or "pending").strip().lower()
    if direction not in {"sent", "received"}:
        return Response({"detail": "Direction must be sent or received."}, status=status.HTTP_400_BAD_REQUEST)
    if bucket not in {"pending", "completed"}:
        return Response({"detail": "Bucket must be pending or completed."}, status=status.HTTP_400_BAD_REQUEST)

    qs = TaskRequest.objects.select_related(
        "task", "created_by_employee", "created_by_admin",
        "recipient_employee", "recipient_admin",
        "decided_by_employee", "decided_by_admin",
    ).prefetch_related("files")
    if actor_kind == "employee":
        qs = qs.filter(created_by_employee_id=actor.id) if direction == "sent" else qs.filter(recipient_employee_id=actor.id)
    elif actor_kind == "admin":
        qs = qs.filter(created_by_admin_id=actor.id) if direction == "sent" else qs.filter(recipient_admin_id=actor.id)

    if bucket == "pending":
        qs = qs.filter(decision_status=TaskRequest.DecisionStatus.PENDING)
    else:
        qs = qs.exclude(decision_status=TaskRequest.DecisionStatus.PENDING)
    return Response(TaskRequestSerializer(qs, many=True).data)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
@parser_classes([MultiPartParser, FormParser, JSONParser])
def decide_task_request(request, req_id):
    """Accept a response, send it for rework, or close the request."""
    actor_kind, actor = _current_task_actor(request)
    if not actor:
        return Response({"detail": "A valid employee or admin session is required."}, status=status.HTTP_403_FORBIDDEN)
    task_request = get_object_or_404(
        TaskRequest.objects.select_related(
            "task", "created_by_employee", "created_by_admin", "recipient_employee", "recipient_admin"
        ), pk=req_id,
    )
    is_creator = (
        (actor_kind == "employee" and task_request.created_by_employee_id == actor.id)
        or (actor_kind == "admin" and task_request.created_by_admin_id == actor.id)
    )
    if not is_creator:
        return Response({"detail": "Only the person who created this request can decide the submitted response."}, status=status.HTTP_403_FORBIDDEN)
    if task_request.decision_status != TaskRequest.DecisionStatus.PENDING:
        return Response({"detail": "This request has already been decided."}, status=status.HTTP_409_CONFLICT)

    decision = str(request.data.get("decision") or "").strip().lower()
    reason = str(request.data.get("reason") or request.data.get("rejection_reason") or "").strip()
    rework_content = str(request.data.get("rework_content") or request.data.get("content") or "").strip()
    uploaded_files = _collect_uploaded_files(request, ("attachments", "attachment", "file", "files"))
    if decision not in {"accept", "rework", "reject"}:
        return Response({"detail": "Decision must be accept, rework, or reject."}, status=status.HTTP_400_BAD_REQUEST)
    latest_round = task_request.rounds.order_by("-round_number").first()
    has_response = bool(
        (latest_round.response_content.strip() if latest_round else task_request.response_content.strip())
        or (latest_round.responded_at if latest_round else task_request.responded_at)
        or (latest_round.files.filter(kind=TaskRequestAttachment.Kind.RESPONSE).exists() if latest_round else task_request.files.filter(kind=TaskRequestAttachment.Kind.RESPONSE, round__isnull=True).exists())
        or (task_request.response_attachment if latest_round is None else False)
    )
    if not has_response:
        return Response({"detail": "The recipient must submit a response before you can decide this request."}, status=status.HTTP_400_BAD_REQUEST)
    if decision == "rework" and not rework_content:
        return Response({"detail": "Please enter the rework instructions."}, status=status.HTTP_400_BAD_REQUEST)
    if decision == "reject" and not reason:
        return Response({"detail": "Please provide a reason for closing this request."}, status=status.HTTP_400_BAD_REQUEST)

    if decision == "rework":
        round_number = (task_request.rounds.order_by("-round_number").values_list("round_number", flat=True).first() or 0) + 1
        rework_round = TaskRequestRound.objects.create(
            task_request=task_request,
            round_number=round_number,
            rework_content=rework_content,
        )
        try:
            for uploaded_file in uploaded_files:
                _save_task_request_attachment(
                    task_request,
                    TaskRequestAttachment.Kind.REWORK,
                    uploaded_file,
                    round_obj=rework_round,
                )
        except Exception as exc:
            rework_round.delete()
            logger.error("Task request rework attachment upload failed: %s", exc)
            return Response({"detail": f"Failed to upload attachment: {str(exc)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        task_request.rejection_reason = ""
        task_request.decided_by_employee = actor if actor_kind == "employee" else None
        task_request.decided_by_admin = actor if actor_kind == "admin" else None
        task_request.decided_at = timezone.now()
        task_request.save(update_fields=["rejection_reason", "decided_by_employee", "decided_by_admin", "decided_at", "updated_at"])
        recipient = task_request.recipient_employee or task_request.recipient_admin
        if recipient:
            send_notification(
                recipient=recipient,
                title="Task request needs rework",
                message=f"{getattr(actor, 'name', 'The requester')} requested rework on '{task_request.task.task_name}'.",
                event_type=Notification.EventType.REQUEST_DECIDED,
                action_url=("/employee/task_requests?tab=external&bucket=pending" if isinstance(recipient, Employee) else "/admin/requests"),
                sender_name=getattr(actor, "name", "The requester"),
            )
        return Response(TaskRequestSerializer(task_request).data)

    task_request.decision_status = TaskRequest.DecisionStatus.ACCEPTED if decision == "accept" else TaskRequest.DecisionStatus.REJECTED
    task_request.rejection_reason = reason if decision == "reject" else ""
    task_request.decided_by_employee = actor if actor_kind == "employee" else None
    task_request.decided_by_admin = actor if actor_kind == "admin" else None
    task_request.decided_at = timezone.now()
    task_request.save(update_fields=[
        "decision_status", "rejection_reason", "decided_by_employee", "decided_by_admin", "decided_at", "updated_at",
    ])

    recipient = task_request.recipient_employee or task_request.recipient_admin
    if recipient:
        decision_label = "accepted" if decision == "accept" else "closed"
        send_notification(
            recipient=recipient,
            title=f"Submitted request {decision_label}",
            message=(
                f"{getattr(actor, 'name', 'The requester')} {decision_label} the request response for "
                f"'{task_request.task.task_name}'."
                + (f" Reason: {reason}" if decision == "reject" else "")
            ),
            event_type=Notification.EventType.REQUEST_DECIDED,
            action_url=(
                "/employee/task_requests?tab=external&bucket=completed"
                if isinstance(recipient, Employee)
                else "/admin/requests"
            ),
            sender_name=getattr(actor, "name", "The requester"),
        )
    return Response(TaskRequestSerializer(task_request).data)


def _can_access_task_requests(request, task):
    actor_kind, actor = _current_task_actor(request)
    if not actor:
        return False
    if _is_admin(request):
        return True

    if actor_kind == "employee":
        if (
            task.assigned_to_id == actor.id
            or task.created_by_employee_id == actor.id
            or task.assigned_by_employee_id == actor.id
        ):
            return True
        if _is_tl(request) and task.assigned_to_id and task.assigned_to.belong_to_tl_id == actor.id:
            return True
        if TaskRequest.objects.filter(task=task).filter(
            Q(created_by_employee_id=actor.id) | Q(recipient_employee_id=actor.id)
        ).exists():
            return True
    elif actor_kind == "admin":
        if (
            task.assigned_to_admin_id == actor.id
            or task.created_by_admin_id == actor.id
            or task.assigned_by_admin_id == actor.id
        ):
            return True
        if TaskRequest.objects.filter(task=task).filter(
            Q(created_by_admin_id=actor.id) | Q(recipient_admin_id=actor.id)
        ).exists():
            return True
    return False


def _collect_uploaded_files(request, field_names):
    collected = []
    seen_ids = set()
    for field in field_names:
        for f in request.FILES.getlist(field):
            if id(f) not in seen_ids:
                seen_ids.add(id(f))
                collected.append(f)
    return collected


def _save_task_request_attachment(task_request, kind, uploaded_file, round_obj=None):
    clean_name = os.path.basename(getattr(uploaded_file, "name", "attachment"))
    now = datetime.datetime.now()
    if hasattr(uploaded_file, "seek"):
        try:
            uploaded_file.seek(0)
        except Exception:
            pass
    file_bytes = uploaded_file.read()
    file_size = len(file_bytes) or getattr(uploaded_file, "size", 0)

    att_obj = None
    if getattr(settings, "USE_S3_STORAGE", False):
        try:
            cf_s3 = ContentFile(file_bytes, name=clean_name)
            att_obj = TaskRequestAttachment.objects.create(
                task_request=task_request,
                round=round_obj,
                kind=kind,
                file=cf_s3,
                name=clean_name,
                size=file_size,
            )
        except Exception as s3_err:
            logger.warning("S3 task request attachment save failed (%s); falling back to local storage.", s3_err)
            att_obj = None

    if att_obj is None:
        local_fs = FileSystemStorage(location=settings.MEDIA_ROOT, base_url=settings.MEDIA_URL)
        subpath = f"task_request_files/{now.strftime('%Y/%m')}/{clean_name}"
        cf_local = ContentFile(file_bytes, name=clean_name)
        saved_rel_path = local_fs.save(subpath, cf_local)
        att_obj = TaskRequestAttachment(
            task_request=task_request,
            round=round_obj,
            kind=kind,
            name=clean_name,
            size=file_size,
        )
        att_obj.file.name = saved_rel_path
        att_obj.file._committed = True
        att_obj.save()
    return att_obj


def _serve_file_response(file_field, clean_name):
    if not file_field:
        raise Http404("File not found")

    content_type, _ = mimetypes.guess_type(clean_name)
    content_type = content_type or "application/octet-stream"

    local_path = os.path.join(settings.MEDIA_ROOT, file_field.name)
    if os.path.exists(local_path):
        return FileResponse(
            open(local_path, "rb"),
            as_attachment=True,
            filename=clean_name,
            content_type=content_type,
        )
    try:
        return FileResponse(
            file_field.open("rb"),
            as_attachment=True,
            filename=clean_name,
            content_type=content_type,
        )
    except Exception:
        return redirect(file_field.url)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_task_request_departments(request):
    """GET /api/tasks/request_departments/ — returns active departments (plus Admin if active admins exist)."""
    from accounts.views import _get_all_active_departments

    depts = list(_get_all_active_departments())
    if Admin.objects.filter(is_active=True).exists() and not any(d.lower() == "admin" for d in depts):
        depts.append("Admin")
    return Response([{"id": d, "name": d} for d in depts])


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_task_request_recipients(request):
    """
    GET /api/tasks/request_recipients/?department=Engineering
    When department is omitted/empty, returns all active employees, TLs (labeled TL-1..TL-3), and Admins.
    When department is provided, returns TLs and employees belonging to that department (or Admins for 'Admin').
    """
    department = (request.query_params.get("department") or "").strip()

    def serialize_employee(emp):
        return {
            "id": emp.id,
            "key": f"employee:{emp.id}",
            "actor_type": "employee",
            "name": emp.name,
            "role": emp.role or "Employee",
            "display_role": _format_employee_display_role(emp),
            "team_lead_slot": emp.team_lead_slot,
            "department": emp.department or "",
        }

    def serialize_admin(adm):
        return {
            "id": adm.id,
            "key": f"admin:{adm.id}",
            "actor_type": "admin",
            "name": adm.name,
            "role": "Admin",
            "display_role": "Admin",
            "team_lead_slot": None,
            "department": "Admin",
        }

    if not department:
        employees = Employee.objects.filter(is_active=True).order_by("department", "team_lead_slot", "name", "id")
        admins = Admin.objects.filter(is_active=True).order_by("name", "id")
        results = [serialize_employee(e) for e in employees] + [serialize_admin(a) for a in admins]
        return Response(results)

    employees = list(
        Employee.objects.filter(is_active=True, department__iexact=department)
        .order_by("team_lead_slot", "name", "id")
    )
    results = [serialize_employee(e) for e in employees]

    if department.lower() == "admin" and not results:
        admins = Admin.objects.filter(is_active=True).order_by("name", "id")
        results = [serialize_admin(a) for a in admins]

    return Response(results)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_task_detail_for_modal(request, pk):
    """
    GET /api/tasks/<int:pk>/detail/
    Returns a single Task payload so notification deep-links can open the task form modal
    directly without adding the task to the user's task list.
    """
    task = get_object_or_404(Task, pk=pk)
    if not _can_access_task_requests(request, task):
        return Response(
            {"detail": "You do not have permission to view this task."},
            status=status.HTTP_403_FORBIDDEN,
        )
    return Response(TaskListSerializer(task).data)


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
@parser_classes([MultiPartParser, FormParser, JSONParser])
def task_requests_view(request, pk):
    """GET/POST /api/tasks/<int:pk>/requests/"""
    task = get_object_or_404(Task, pk=pk)
    if not _can_access_task_requests(request, task):
        return Response(
            {"detail": "You do not have permission to view or send requests on this task."},
            status=status.HTTP_403_FORBIDDEN,
        )

    actor_kind, actor = _current_task_actor(request)

    if request.method == "POST":
        recipient_department = (
            request.data.get("recipient_department")
            or request.data.get("department")
            or ""
        ).strip()
        recipient_key = (request.data.get("recipient_key") or "").strip()
        recipient_type = (request.data.get("recipient_type") or "").strip().lower()
        recipient_id_raw = request.data.get("recipient_id") or request.data.get("user_id")
        content = str(request.data.get("content") or request.data.get("message") or "").strip()

        if recipient_key and ":" in recipient_key:
            key_type, key_id = recipient_key.split(":", 1)
            recipient_type = key_type.strip().lower()
            recipient_id_raw = key_id.strip()

        if not recipient_id_raw:
            return Response({"detail": "Please select a user."}, status=status.HTTP_400_BAD_REQUEST)
        if not content:
            return Response({"detail": "Request content cannot be empty."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            recipient_id = int(recipient_id_raw)
        except (TypeError, ValueError):
            return Response({"detail": "Invalid recipient user selected."}, status=status.HTTP_400_BAD_REQUEST)

        if not recipient_type:
            recipient_type = "admin" if recipient_department.lower() == "admin" and not Employee.objects.filter(
                pk=recipient_id, is_active=True, department__iexact="admin"
            ).exists() else "employee"

        recipient_employee = None
        recipient_admin = None
        recipient_obj = None
        if recipient_type == "admin":
            recipient_admin = get_object_or_404(Admin, pk=recipient_id, is_active=True)
            recipient_obj = recipient_admin
            if not recipient_department:
                recipient_department = "Admin"
        elif recipient_type == "employee":
            recipient_employee = get_object_or_404(Employee, pk=recipient_id, is_active=True)
            recipient_obj = recipient_employee
            if not recipient_department:
                recipient_department = recipient_employee.department or ""
        else:
            return Response({"detail": "Invalid recipient type."}, status=status.HTTP_400_BAD_REQUEST)

        uploaded_files = _collect_uploaded_files(request, ("attachments", "attachment", "file", "files"))

        create_kwargs = {
            "task": task,
            "recipient_department": recipient_department,
            "recipient_employee": recipient_employee,
            "recipient_admin": recipient_admin,
            "content": content,
        }
        if actor_kind == "employee":
            create_kwargs["created_by_employee"] = actor
        else:
            create_kwargs["created_by_admin"] = actor

        task_request = TaskRequest.objects.create(**create_kwargs)

        try:
            for uploaded_file in uploaded_files:
                _save_task_request_attachment(
                    task_request,
                    TaskRequestAttachment.Kind.REQUEST,
                    uploaded_file,
                )
        except Exception as exc:
            task_request.delete()
            logger.error("Task request attachment upload failed: %s", exc)
            return Response(
                {"detail": f"Failed to upload attachment: {str(exc)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        is_same_actor = (
            (actor_kind == "employee" and recipient_employee is not None and recipient_employee.id == actor.id)
            or (actor_kind == "admin" and recipient_admin is not None and recipient_admin.id == actor.id)
        )
        if recipient_obj is not None and not is_same_actor:
            sender_name = getattr(actor, "name", "A teammate")
            send_notification(
                recipient=recipient_obj,
                title="New request on task",
                message=f"{sender_name} sent you a request on '{task.task_name}': {content[:180]}",
                event_type=Notification.EventType.REQUEST_CREATED,
                action_url=_task_request_notification_url(task, recipient_obj, subtab="receive"),
                sender_name=sender_name,
            )

        task_request = TaskRequest.objects.prefetch_related("files").get(pk=task_request.pk)
        return Response(TaskRequestSerializer(task_request).data, status=status.HTTP_201_CREATED)

    base_qs = TaskRequest.objects.filter(task=task).select_related(
        "created_by_admin",
        "created_by_employee",
        "recipient_admin",
        "recipient_employee",
    ).prefetch_related("files")
    if actor_kind == "employee":
        sent_qs = base_qs.filter(created_by_employee_id=actor.id)
        received_qs = base_qs.filter(recipient_employee_id=actor.id)
    else:
        sent_qs = base_qs.filter(created_by_admin_id=actor.id)
        received_qs = base_qs.filter(recipient_admin_id=actor.id)

    return Response({
        "sent": TaskRequestSerializer(sent_qs, many=True).data,
        "received": TaskRequestSerializer(received_qs, many=True).data,
    })


@api_view(["POST"])
@permission_classes([IsAuthenticated])
@parser_classes([MultiPartParser, FormParser, JSONParser])
def submit_task_request_requirement(request, pk, req_id):
    """
    POST /api/tasks/<int:pk>/requests/<int:req_id>/submit_requirement/
    Receiver-only endpoint to submit requirement content and/or multiple attachments.
    """
    task = get_object_or_404(Task, pk=pk)
    task_request = get_object_or_404(TaskRequest, pk=req_id, task_id=pk)
    actor_kind, actor = _current_task_actor(request)

    is_receiver = (
        (actor_kind == "employee" and task_request.recipient_employee_id == actor.id)
        or (actor_kind == "admin" and task_request.recipient_admin_id == actor.id)
    )
    if not is_receiver:
        return Response(
            {"detail": "Only the recipient of this request can submit the requirement."},
            status=status.HTTP_403_FORBIDDEN,
        )

    response_content = str(
        request.data.get("response_content")
        or request.data.get("content")
        or ""
    ).strip()
    uploaded_files = _collect_uploaded_files(
        request,
        ("response_attachments", "response_attachment", "attachments", "attachment", "file", "files"),
    )

    current_round = task_request.rounds.order_by("-round_number").first()
    already_responded = bool(
        (current_round.response_content.strip() if current_round else task_request.response_content.strip())
        or (current_round.responded_at if current_round else task_request.responded_at)
        or (current_round.files.filter(kind=TaskRequestAttachment.Kind.RESPONSE).exists() if current_round else task_request.files.filter(kind=TaskRequestAttachment.Kind.RESPONSE, round__isnull=True).exists())
        or (task_request.response_attachment if current_round is None else False)
    )
    if already_responded:
        return Response({"detail": "This response is already submitted. Wait for the requester to accept it or ask for rework."}, status=status.HTTP_409_CONFLICT)

    if not response_content and not uploaded_files:
        return Response(
            {"detail": "Please provide requirement content or attach at least one file."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    responded_at = timezone.now()
    if current_round:
        current_round.response_content = response_content
        current_round.responded_at = responded_at
        current_round.save(update_fields=["response_content", "responded_at"])
    else:
        task_request.response_content = response_content
        task_request.responded_at = responded_at
        task_request.save(update_fields=["response_content", "responded_at", "updated_at"])

    try:
        for uploaded_file in uploaded_files:
            _save_task_request_attachment(
                task_request,
                TaskRequestAttachment.Kind.RESPONSE,
                uploaded_file,
                round_obj=current_round,
            )
    except Exception as exc:
        logger.error("Task request response upload failed: %s", exc)
        return Response(
            {"detail": f"Failed to upload attachment: {str(exc)}"},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    sender_obj = task_request.created_by_employee or task_request.created_by_admin
    is_same_actor = (
        (actor_kind == "employee" and task_request.created_by_employee_id == actor.id)
        or (actor_kind == "admin" and task_request.created_by_admin_id == actor.id)
    )
    if sender_obj is not None and not is_same_actor:
        responder_name = getattr(actor, "name", "A teammate")
        preview = response_content[:180] if response_content else (
            uploaded_files[0].name if uploaded_files else "Requirement submitted"
        )
        send_notification(
            recipient=sender_obj,
            title="Request requirement submitted",
            message=f"{responder_name} submitted requirement on '{task.task_name}': {preview}",
            event_type=Notification.EventType.TASK_SUBMITTED,
            action_url=_task_request_notification_url(task, sender_obj, subtab="send"),
            sender_name=responder_name,
        )

    task_request = TaskRequest.objects.prefetch_related("files").get(pk=task_request.pk)
    return Response(TaskRequestSerializer(task_request).data)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def download_task_request_file(request, pk, req_id, file_id):
    """GET /api/tasks/<int:pk>/requests/<int:req_id>/files/<int:file_id>/download/"""
    task = get_object_or_404(Task, pk=pk)
    if not _can_access_task_requests(request, task):
        return Response(
            {"detail": "You do not have permission to download this attachment."},
            status=status.HTTP_403_FORBIDDEN,
        )

    task_request = get_object_or_404(TaskRequest, pk=req_id, task_id=pk)
    att = get_object_or_404(TaskRequestAttachment, pk=file_id, task_request=task_request)
    clean_name = att.name or (os.path.basename(att.file.name) if att.file else "attachment")
    return _serve_file_response(att.file, clean_name)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def download_task_request_attachment(request, pk, req_id):
    """GET /api/tasks/<int:pk>/requests/<int:req_id>/download/"""
    task = get_object_or_404(Task, pk=pk)
    if not _can_access_task_requests(request, task):
        return Response(
            {"detail": "You do not have permission to download this attachment."},
            status=status.HTTP_403_FORBIDDEN,
        )

    task_request = get_object_or_404(TaskRequest, pk=req_id, task_id=pk)
    first_file = task_request.files.filter(kind=TaskRequestAttachment.Kind.REQUEST).first()
    if first_file:
        clean_name = first_file.name or os.path.basename(first_file.file.name)
        return _serve_file_response(first_file.file, clean_name)

    clean_name = task_request.attachment_name or (
        os.path.basename(task_request.attachment.name) if task_request.attachment else "attachment"
    )
    return _serve_file_response(task_request.attachment, clean_name)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def download_task_request_response_attachment(request, pk, req_id):
    """GET /api/tasks/<int:pk>/requests/<int:req_id>/download_response/"""
    task = get_object_or_404(Task, pk=pk)
    if not _can_access_task_requests(request, task):
        return Response(
            {"detail": "You do not have permission to download this attachment."},
            status=status.HTTP_403_FORBIDDEN,
        )

    task_request = get_object_or_404(TaskRequest, pk=req_id, task_id=pk)
    first_file = task_request.files.filter(kind=TaskRequestAttachment.Kind.RESPONSE).first()
    if first_file:
        clean_name = first_file.name or os.path.basename(first_file.file.name)
        return _serve_file_response(first_file.file, clean_name)

    clean_name = task_request.response_attachment_name or (
        os.path.basename(task_request.response_attachment.name) if task_request.response_attachment else "attachment"
    )
    return _serve_file_response(task_request.response_attachment, clean_name)
