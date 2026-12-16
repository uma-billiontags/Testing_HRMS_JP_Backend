# tasks/notification_utils.py

from tasks.models import Notification
from accounts.models import Employee, Admin
from urllib.parse import urlencode
import json
from django.utils import timezone


def _available_department_team_lead(department):
    """Return the first checked-in TL for a department, honoring TL-1..TL-3."""
    if not department:
        return None
    from attendance.models import Attendance

    today = timezone.localdate()
    checked_in_ids = set(Attendance.objects.filter(
        date=today,
        employee__isnull=False,
        in_time__isnull=False,
        out_time__isnull=True,
        employee__is_active=True,
        employee__department__iexact=department,
        employee__role__iregex=r"^(tl|team lead)$",
    ).values_list("employee_id", flat=True))
    if not checked_in_ids:
        return None
    return Employee.objects.filter(
        pk__in=checked_in_ids,
        is_active=True,
        department__iexact=department,
        role__iregex=r"^(tl|team lead)$",
    ).order_by("team_lead_slot", "id").first()


def _route_department_request(task, recipient):
    previous_recipient_id = task.department_request_recipient_id
    if previous_recipient_id == (recipient.id if recipient else None):
        return

    task.department_request_recipient = recipient
    task.save(update_fields=["department_request_recipient"])

    task_request_notifications = Notification.objects.filter(
        event_type=Notification.EventType.REQUEST_CREATED,
        is_read=False,
        action_url__contains=f"task={task.pk}&department_request_status=",
    )
    if recipient:
        task_request_notifications.exclude(recipient_employee=recipient).update(is_read=True)
        if task_request_notifications.filter(recipient_employee=recipient).exists():
            return
    else:
        task_request_notifications.update(is_read=True)

    creator = task.created_by_employee
    if recipient and creator:
        send_notification(
            recipient=recipient,
            title="New task request from another department",
            message=f"{creator.name} requested help with '{task.task_name}'. Review the request in Departments.",
            event_type=Notification.EventType.REQUEST_CREATED,
            action_url=department_task_notification_url(
                task,
                view="requests",
                department=task.department,
                request_status="pending",
            ),
            sender_name=creator.name,
        )


def route_pending_department_requests(department):
    """Route pending requests to the first checked-in TL, or hold until check-in."""
    if not department:
        return
    from tasks.models import Task
    from django.db.models import Q

    pending_tasks = Task.objects.filter(
        department__iexact=department,
        department_request_status=Task.DepartmentRequestStatus.PENDING,
        assigned_to__isnull=False,
        created_by_employee__isnull=False,
    ).filter(~Q(created_by_employee__department__iexact=department))
    for task in pending_tasks.select_related("created_by_employee"):
        recipient = _available_department_team_lead(department)
        _route_department_request(task, recipient)


def department_task_notification_url(task, *, view, department, mode=None, request_status=None, tab="list"):
    """Build a deep link into a team lead's department task workspace."""
    params = {
        "department_view": view,
        "department_name": department,
        "mode": mode or ("interteam" if getattr(task, "inter_team_workflow_id", None) else "recurring" if task.recurring_source_id else "normal"),
        "tab": tab,
        "task": task.pk,
    }
    if request_status:
        params["department_request_status"] = request_status
    if view == "all":
        mode_value = params["mode"]
        params["tab_context"] = json.dumps(["department_mine", mode_value, department, "general"])
    return f"/employee/departments?{urlencode(params)}"


def notify_department_request_created(task):
    """Route a new request to one checked-in destination-department TL."""
    creator = task.created_by_employee
    if (
        creator is None
        or task.assigned_to_id is None
        or not task.department
        or (creator.department or "").strip().casefold() == task.department.strip().casefold()
    ):
        return

    _route_department_request(task, _available_department_team_lead(task.department))


def task_notification_url(task, recipient, tab="list", team_context=False):
    """Return a route that opens this task in the recipient's workspace."""
    if isinstance(recipient, Admin):
        mode = "interteam" if getattr(task, "inter_team_workflow_id", None) else None
        if mode and tab == "submitted":
            tab = "review"
        return f"/admin/task_workspace?tab={tab}&task={task.pk}" + (f"&mode={mode}" if mode else "")
    if isinstance(recipient, Employee):
        if getattr(task, "inter_team_workflow_id", None):
            return f"/employee/interteam_tasks?tab={tab}&task={task.pk}"
        is_tl = (recipient.role or "").strip().lower() in {"tl", "team lead"}
        is_reporter = task.assigned_by_employee_id == recipient.id or task.created_by_employee_id == recipient.id
        is_team_task = bool(
            team_context
            or (is_tl and is_reporter and task.assigned_to_id
                and task.assigned_to.belong_to_tl_id == recipient.id)
        )
        if is_team_task:
            team_tab = "review" if tab == "submitted" else tab
            return f"/employee/team_tasks?mode={'recurring' if task.recurring_source_id else 'normal'}&tab={team_tab}&task={task.pk}"
        route = "/employee/recurring_tasks" if task.recurring_source_id else "/employee/normal_tasks"
        return f"{route}?tab={tab}&task={task.pk}"
    return ""


def send_notification(recipient, title, message, event_type, action_url="", sender_name=""):
    """
    Creates a Notification record for either an Employee or an Admin.
    recipient can be an Employee instance, Admin instance, or a SimplePrincipal wrapper.
    """
    if not recipient:
        return None

    kwargs = {
        "title": title,
        "message": message,
        "event_type": event_type,
        "action_url": action_url,
        "sender_name": sender_name,
    }

    if isinstance(recipient, Employee):
        kwargs["recipient_employee"] = recipient
    elif isinstance(recipient, Admin):
        kwargs["recipient_admin"] = recipient
    elif hasattr(recipient, "role"):
        if recipient.role == "admin":
            kwargs["recipient_admin"] = recipient.instance
        else:
            kwargs["recipient_employee"] = recipient.instance
    else:
        return None

    try:
        return Notification.objects.create(**kwargs)
    except Exception as e:
        # Failsafe logging so a notification creation never breaks the primary business logic
        print(f"Failed to create notification: {e}")
        return None
