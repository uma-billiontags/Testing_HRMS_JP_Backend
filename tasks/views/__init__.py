# tasks/views/__init__.py

from .task_views import (
    create_task, assign_task, edit_task, delete_task, create_and_assign_task, get_all_departments,
    get_departments_overview, get_department_projects, get_project_tasks, quick_create_task,
    task_attachments_view, task_comments_view, download_task_attachment,
    get_all_employees, get_priority_choices, get_all_admins, get_admin_my_tasks,
    get_all_reporters, decide_department_request,
)
from .task_request_views import (
    get_task_request_departments, get_task_request_recipients,
    get_task_detail_for_modal, task_requests_view,
    task_request_inbox, decide_task_request,
    submit_task_request_requirement, download_task_request_file,
    download_task_request_attachment, download_task_request_response_attachment,
)
from .timer_views import (
    get_active_session, start_task, pause_task, resume_task,
    submit_task, get_task_sessions,
)
from .review_views import (
    get_review_tasks, get_tl_review_tasks, start_review,
    approve_task, request_rework, get_rework_tasks
)
from .interteam_views import create_interteam_workflow, get_interteam_tasks
from .lifecycle_views import (
    hold_task, release_hold, cancel_task,
)
from .activity_views import (
    get_all_activity, get_my_activity,
)
from .report_views import (
    get_admin_reports, get_my_reports, get_employee_rating_trends, get_daily_timeline,
    get_assigned_hours_tracking, get_monthly_performance_report,
)

from .recurring import (
    get_recurring_tasks, create_recurring_task, stop_recurring_task, generate_recurring_tasks, get_all_tasks,
    get_my_tasks, get_tl_tasks, get_my_recurring_tasks, toggle_recurring_date, get_assigned_recurring_tasks,
    recurring_task_detail
)

from .notification_views import (
    get_notifications, get_unread_notification_count, mark_notification_read, mark_all_notifications_read,
    get_department_request_notification_count, mark_department_request_notifications_read,
)

from .utils import (health_check)
