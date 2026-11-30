# tasks/notification_utils.py

from tasks.models import Notification
from accounts.models import Employee, Admin


def task_notification_url(task, recipient, tab="list", team_context=False):
    """Return a route that opens this task in the recipient's workspace."""
    if isinstance(recipient, Admin):
        return f"/admin/task_workspace?tab={tab}&task={task.pk}"
    if isinstance(recipient, Employee):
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
