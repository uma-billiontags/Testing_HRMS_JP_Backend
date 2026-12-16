# tasks/serializers.py

from rest_framework import serializers
from django.db.models import Q
from .models import Task, TimerSession, RecurringTaskDefinition, TaskAttachment, Notification, TaskRequest, TaskRequestAttachment
from django.core.validators import URLValidator
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from urllib.parse import parse_qs, urlparse
import re


class TaskAttachmentSerializer(serializers.ModelSerializer):
    name = serializers.SerializerMethodField()
    size = serializers.SerializerMethodField()
    file = serializers.SerializerMethodField()

    class Meta:
        model = TaskAttachment
        fields = ["id", "file", "name", "size", "uploaded_at", "uploaded_by", "uploaded_by_admin", "is_creation_attachment"]

    def get_name(self, obj):
        import os
        return os.path.basename(obj.file.name) if obj.file else "attachment"

    def get_size(self, obj):
        try:
            if not obj.file:
                return 0
            import os
            from django.conf import settings
            local_path = os.path.join(settings.MEDIA_ROOT, obj.file.name)
            if os.path.exists(local_path):
                return os.path.getsize(local_path)
            return obj.file.size
        except Exception:
            return 0

    def get_file(self, obj):
        if not obj.file:
            return ""
        import os
        from django.conf import settings
        local_path = os.path.join(settings.MEDIA_ROOT, obj.file.name)
        if os.path.exists(local_path):
            return f"{settings.MEDIA_URL}{obj.file.name}"
        try:
            return obj.file.url
        except Exception:
            return f"{settings.MEDIA_URL}{obj.file.name}"


class TaskListSerializer(serializers.ModelSerializer):
    """
    Used for the task table. assigned_to_name / department_name / assigned_by_name
    are derived — department isn't its own table, it's just Employee.department,
    so we read it off whichever employee the task is currently assigned to.
    Uses SerializerMethodField (not a dotted `source=`) so unassigned tasks
    (assigned_to = None) don't blow up with an AttributeError.

    assigned_to_name / assignee_role are now generic across the Employee OR
    Admin assignee — see Task.assignee_name / Task.assignee_role.
    """
    assigned_to_name = serializers.SerializerMethodField()
    assignee_role = serializers.SerializerMethodField()      # "employee" | "admin" | None
    created_by_role = serializers.SerializerMethodField()   # "admin" | "tl" — lets the UI badge TL-created tasks
    department_name = serializers.SerializerMethodField()
    assigned_by_name = serializers.SerializerMethodField()
    reporter_key = serializers.SerializerMethodField()
    has_active_session = serializers.SerializerMethodField()
    is_recurring = serializers.SerializerMethodField()
    approved_by_name = serializers.SerializerMethodField()
    created_by_name = serializers.SerializerMethodField()
    department_request_decided_by_name = serializers.SerializerMethodField()
    attachments = TaskAttachmentSerializer(many=True, read_only=True)
    assignees = serializers.SerializerMethodField()
    inter_team_task_id = serializers.SerializerMethodField()
    inter_team_sequence = serializers.IntegerField(read_only=True)
    inter_team_total_steps = serializers.SerializerMethodField()
    inter_team_current_step = serializers.SerializerMethodField()
    inter_team_status = serializers.SerializerMethodField()
    inter_team_is_active = serializers.BooleanField(read_only=True)

    class Meta:
        model = Task
        fields = [
            "id", "task_id", "sub_task_id", "department", "project_name", "task_name", "task_details",
            "assigned_to", "assigned_to_admin", "assigned_to_name", "assignee_role", "department_name",
            "assigned_by_name", "assigned_by_admin", "assigned_by_employee", "reporter_key",
            "created_by_admin", "created_by_employee",
            "department_request_status", "department_request_decided_by", "department_request_recipient", "department_request_decided_at",
            "department_request_decided_by_name",
            "priority", "start_date", "assigned_date", "due_date", "due_time", "allotted_time",
            "task_status", "total_time_taken", "remaining_or_over_time",
            "task_sheet_link", "employee_remarks", "submitted_date",
            "quality_of_task", "rating", "admin_remarks", "reviewed_date", "approved_by_name",
            "rework_count", "has_active_session", "created_by_role", "created_by_name", "attachments", "cancel_reason",
            "is_recurring", "recurring_source", "task_creation_attachments", "assignees",
            "inter_team_task_id", "inter_team_sequence", "inter_team_total_steps",
            "inter_team_current_step", "inter_team_status", "inter_team_is_active",
        ]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if instance.inter_team_workflow_id:
            data["task_id"] = instance.inter_team_workflow.workflow_id
        return data

    def get_inter_team_task_id(self, obj):
        return obj.inter_team_workflow.workflow_id if obj.inter_team_workflow_id else None

    def get_inter_team_total_steps(self, obj):
        return obj.inter_team_workflow.total_steps if obj.inter_team_workflow_id else None

    def get_inter_team_current_step(self, obj):
        return obj.inter_team_workflow.current_step if obj.inter_team_workflow_id else None

    def get_inter_team_status(self, obj):
        return obj.inter_team_workflow.status if obj.inter_team_workflow_id else None

    def get_assignees(self, obj):
        return [
            {
                "id": assignment.id,
                "employee_id": assignment.employee_id,
                "admin_id": assignment.admin_id,
                "name": assignment.assignee_name,
                "role": assignment.assignee_role,
                "allotted_time": str(assignment.allotted_time),
                "status": assignment.status,
            }
            for assignment in obj.assignments.all()
        ]

    def get_reporter_key(self, obj):
        admin_id = obj.assigned_by_admin_id
        employee_id = obj.assigned_by_employee_id
        if admin_id:
            return f"admin_{admin_id}"
        if employee_id:
            return f"tl_{employee_id}"
        return None

    def get_is_recurring(self, obj):
        return obj.recurring_source_id is not None

    def get_approved_by_name(self, obj):
        reviewer = obj.reviewed_by_admin or obj.reviewed_by_employee
        return reviewer.name if reviewer else None

    def get_created_by_name(self, obj):
        creator = obj.created_by_admin or obj.created_by_employee
        return creator.name if creator else None

    def get_department_request_decided_by_name(self, obj):
        return obj.department_request_decided_by.name if obj.department_request_decided_by_id else None

    def get_assigned_to_name(self, obj):
        return obj.assignee_name

    def get_assignee_role(self, obj):
        return obj.assignee_role

    def get_department_name(self, obj):
        # Admin tasks have no department
        if obj.assigned_to_admin_id:
            return None
        # Prefer task's explicit department if set, else fallback to assigned employee's department
        if obj.department:
            return obj.department
        return obj.assigned_to.department if obj.assigned_to_id else None

    def get_assigned_by_name(self, obj):
        return obj.assigned_by_name

    def get_created_by_role(self, obj):
        return obj.created_by_role

    def get_has_active_session(self, obj):
        # Falls back to a query only if the view forgot to use task_list_queryset().
        if hasattr(obj, "_has_active_session"):
            return obj._has_active_session
        return obj.sessions.filter(end_time__isnull=True).exists()


def serialize_assignment_task(assignment):
    """Return the shared task with fields scoped to one assignee's work row."""
    data = TaskListSerializer(assignment.task).data
    data.update({
        "assignment_id": assignment.id,
        "assigned_to": assignment.employee_id,
        "assigned_to_admin": assignment.admin_id,
        "assigned_to_name": assignment.assignee_name,
        "assignee_role": assignment.assignee_role,
        "allotted_time": str(assignment.allotted_time),
        "task_status": assignment.status,
        "total_time_taken": str(assignment.total_time_taken),
        "remaining_or_over_time": str(assignment.allotted_time - assignment.total_time_taken),
        "task_sheet_link": assignment.task_sheet_link,
        "employee_remarks": assignment.employee_remarks,
        "submitted_date": assignment.submitted_date,
        "quality_of_task": assignment.quality_of_task,
        "rating": assignment.rating,
        "admin_remarks": assignment.reviewer_remarks,
        "reviewed_date": assignment.reviewed_date,
        "approved_by_name": (
            assignment.reviewed_by_admin.name if assignment.reviewed_by_admin_id
            else assignment.reviewed_by_employee.name if assignment.reviewed_by_employee_id
            else None
        ),
        "rework_count": assignment.rework_count,
    })
    if assignment.employee_id:
        data["has_active_session"] = assignment.task.sessions.filter(
            employee_id=assignment.employee_id, end_time__isnull=True,
        ).exists()
        data["attachments"] = [
            attachment for attachment in data.get("attachments", [])
            if attachment.get("is_creation_attachment") or attachment.get("uploaded_by") == assignment.employee_id
        ]
    elif assignment.admin_id:
        data["has_active_session"] = assignment.task.sessions.filter(
            admin_id=assignment.admin_id, end_time__isnull=True,
        ).exists()
        data["attachments"] = [
            attachment for attachment in data.get("attachments", [])
            if attachment.get("is_creation_attachment") or attachment.get("uploaded_by_admin") == assignment.admin_id
        ]
    return data


class TaskCreateSerializer(serializers.ModelSerializer):
    """
    Step 1 of the two-step flow: just the name and details. assigned_by is
    set in the view from the logged-in admin, never from the request body.
    """
    class Meta:
        model = Task
        fields = ["project_name", "task_name", "task_details"]

    def validate_task_name(self, value):
        if not value.strip():
            raise serializers.ValidationError("Task name cannot be blank.")
        return value


class TaskAssignSerializer(serializers.ModelSerializer):
    """
    Step 2: assign / reassign. Now supports assigning to either an Employee
    (assigned_to) OR an Admin (assigned_to_admin) — exactly one must be set.
    Whichever wins clears the other FK so a reassignment never leaves a
    stale pointer behind.
    """
    class Meta:
        model = Task
        fields = ["assigned_to", "assigned_to_admin", "priority", "start_date", "due_date", "due_time", "allotted_time"]
        extra_kwargs = {
            "assigned_to": {"required": False},
            "assigned_to_admin": {"required": False},
            "priority": {"required": True},
            "due_date": {"required": False},
            "allotted_time": {"required": True},
        }

    def validate(self, attrs):
        assigned_to = attrs.get("assigned_to")
        assigned_to_admin = attrs.get("assigned_to_admin")
        if not assigned_to and not assigned_to_admin:
            raise serializers.ValidationError("Assign this task to either an employee or an admin.")
        if assigned_to and assigned_to_admin:
            raise serializers.ValidationError("Assign to either an employee or an admin, not both.")
        return attrs

    def save(self, **kwargs):
        if self.validated_data.get("assigned_to_admin"):
            self.validated_data["assigned_to"] = None
            if hasattr(self, "instance") and self.instance:
                self.instance.department = ""
        elif self.validated_data.get("assigned_to"):
            self.validated_data["assigned_to_admin"] = None
        return super().save(**kwargs)


class TimerSessionSerializer(serializers.ModelSerializer):
    """Read-only — used to show session history for a task."""
    class Meta:
        model = TimerSession
        fields = ["id", "start_time", "end_time", "duration_seconds", "is_rework_session"]


class TaskSubmitSerializer(serializers.Serializer):
    """
    Body for POST /api/tasks/<id>/submit/. task_sheet_link is stored as
    entered, no URL validation, per the flowchart's confirmed constraints.
    """
    task_sheet_link = serializers.CharField(required=True, allow_blank=False)
    employee_remarks = serializers.CharField(required=False, allow_blank=True, default="")

    def validate_task_sheet_link(self, value):
        value = value.strip()
        validator = URLValidator(schemes=["http", "https"])
        try:
            validator(value)
        except DjangoValidationError:
            raise serializers.ValidationError("Enter a valid http:// or https:// URL.")
        return value


class ReviewApproveSerializer(serializers.Serializer):
    quality_of_task = serializers.ChoiceField(choices=Task.Quality.choices)
    rating = serializers.IntegerField(min_value=1, max_value=5)
    admin_remarks = serializers.CharField(required=False, allow_blank=True, default="")


class ReviewReworkSerializer(serializers.Serializer):
    admin_remarks = serializers.CharField(required=True, allow_blank=False)


class TaskCreateAssignSerializer(serializers.ModelSerializer):
    """
    Combined create+assign in one shot. Same required fields as
    TaskAssignSerializer, plus task_name/task_details from TaskCreateSerializer.
    Used by POST /api/tasks/create_and_assign/. Supports assigning to either
    an Employee or an Admin — see TaskAssignSerializer's validate()/save().
    """
    class Meta:
        model = Task
        fields = [
            "project_name", "task_name", "task_details", "department",
            "assigned_to", "assigned_to_admin", "priority", "start_date", "due_date", "due_time", "allotted_time",
        ]
        extra_kwargs = {
            "assigned_to": {"required": False},
            "assigned_to_admin": {"required": False},
            "priority": {"required": True},
            "start_date": {"required": False},
            "due_date": {"required": False},
            "allotted_time": {"required": True},
        }

    def to_internal_value(self, data):
        mutable_data = data.copy() if hasattr(data, "copy") else dict(data)
        if ("allotted_hours" in mutable_data or "allotted_minutes" in mutable_data) and "allotted_time" not in mutable_data:
            h = float(mutable_data.get("allotted_hours") or 0)
            m = float(mutable_data.get("allotted_minutes") or 0)
            mutable_data["allotted_time"] = round(h + (m / 60.0), 2)
        if "due_time" in mutable_data and mutable_data["due_time"]:
            from .views.task_views import parse_due_time
            parsed_time = parse_due_time(mutable_data["due_time"])
            if parsed_time:
                mutable_data["due_time"] = parsed_time
        return super().to_internal_value(mutable_data)

    def validate_task_name(self, value):
        if not value.strip():
            raise serializers.ValidationError("Task name cannot be blank.")
        return value

    def validate(self, attrs):
        assigned_to = attrs.get("assigned_to")
        assigned_to_admin = attrs.get("assigned_to_admin")
        department = attrs.get("department")
        if not assigned_to and not assigned_to_admin:
            raise serializers.ValidationError("Assign this task to either an employee or an admin.")
        if assigned_to and assigned_to_admin:
            raise serializers.ValidationError("Assign to either an employee or an admin, not both.")
        if assigned_to and department:
            if assigned_to.department and assigned_to.department.strip().lower() != department.strip().lower():
                raise serializers.ValidationError(
                    f"Employee '{assigned_to.name}' belongs to department '{assigned_to.department}', not '{department}'."
                )
        if assigned_to_admin:
            attrs["department"] = ""
        return attrs

    def save(self, **kwargs):
        if self.validated_data.get("assigned_to_admin"):
            self.validated_data["assigned_to"] = None
            self.validated_data["department"] = ""
        elif self.validated_data.get("assigned_to"):
            self.validated_data["assigned_to_admin"] = None
        return super().save(**kwargs)


class RecurringTaskDefinitionSerializer(serializers.ModelSerializer):
    """Read view — used by the admin's recurring-tasks management screen."""
    assigned_to_name = serializers.SerializerMethodField()
    created_by_name = serializers.SerializerMethodField()
    can_manage = serializers.SerializerMethodField()
    assignee_role = serializers.SerializerMethodField()   # NEW — "employee" | "admin" | None

    class Meta:
        model = RecurringTaskDefinition
        fields = [
            "id", "project_name", "department", "task_name", "task_details",
            "assigned_to", "assigned_to_admin", "assigned_to_name", "assignee_role",  # CHANGED
            "priority", "allotted_time", "frequency", "start_date", "end_date", "weekdays",
            "excluded_dates",  # <-- ADD THIS
            "is_active", "created_at", "created_by_name", "can_manage",
        ]

    def get_assigned_to_name(self, obj):
        return obj.assignee_name   # CHANGED — generic, not obj.assigned_to.name

    def get_assignee_role(self, obj):
        return obj.assignee_role

    def get_created_by_name(self, obj):
        if obj.created_by_admin_id:
            return obj.created_by_admin.name
        if obj.created_by_employee_id:
            return obj.created_by_employee.name
        return "â€”"

    def get_can_manage(self, obj):
        request = self.context.get("request")
        principal = getattr(request.user, "instance", None) if request else None
        if principal is None:
            return False
        if getattr(request.user, "role", None) == "admin":
            return obj.created_by_admin_id == principal.id
        return obj.created_by_employee_id == principal.id


class RecurringTaskDefinitionCreateSerializer(serializers.ModelSerializer):
    """Write view — used by the Create Task modal when 'Repeats Daily' is checked."""
    weekdays = serializers.ListField(
        child=serializers.IntegerField(min_value=0, max_value=6),
        required=True,
    )

    class Meta:
        model = RecurringTaskDefinition
        fields = [
            "project_name", "department", "task_name", "task_details", "assigned_to", "assigned_to_admin",  # CHANGED
            "priority", "allotted_time", "start_date", "end_date", "weekdays",
        ]
        extra_kwargs = {
            "project_name": {"required": False},   # optional, matches Task.project_name being blank=True
            "department": {"required": False},
            "assigned_to": {"required": False},
            "assigned_to_admin": {"required": False},   # NEW
            "priority": {"required": True},
            "allotted_time": {"required": True},
            "start_date": {"required": True},
        }

    def validate_task_name(self, value):
        if not value.strip():
            raise serializers.ValidationError("Task name cannot be blank.")
        return value

    def validate(self, attrs):
        end_date = attrs.get("end_date", getattr(self.instance, "end_date", None))
        start_date = attrs.get("start_date", getattr(self.instance, "start_date", None))
        if "start_date" in attrs and start_date < timezone.localdate():
            raise serializers.ValidationError({"start_date": "Start date cannot be before today."})
        if end_date and start_date and end_date < start_date:
            raise serializers.ValidationError({"end_date": "End date can't be before start date."})

        # Recurring rules may be unassigned until the admin fills in the schedule.
        assigned_to = attrs.get("assigned_to")
        assigned_to_admin = attrs.get("assigned_to_admin")
        if assigned_to and assigned_to_admin:
            raise serializers.ValidationError("Assign to either an employee or an admin, not both.")
        return attrs

    def save(self, **kwargs):
        # NEW — whichever wins clears the other FK
        if self.validated_data.get("assigned_to_admin"):
            self.validated_data["assigned_to"] = None
        elif self.validated_data.get("assigned_to"):
            self.validated_data["assigned_to_admin"] = None
        return super().save(**kwargs)


class NotificationSerializer(serializers.ModelSerializer):
    action_url = serializers.SerializerMethodField()
    task_id = serializers.SerializerMethodField()
    sub_task_id = serializers.SerializerMethodField()
    task_db_id = serializers.SerializerMethodField()
    is_task_in_user_workspace = serializers.SerializerMethodField()

    class Meta:
        model = Notification
        fields = [
            "id", "sender_name", "title", "message", "event_type",
            "action_url", "task_id", "sub_task_id", "task_db_id",
            "is_task_in_user_workspace", "is_read", "created_at"
        ]

    def _get_notification_task(self, obj):
        if not hasattr(self, "_notification_task_cache"):
            self._notification_task_cache = {}
        if obj.pk in self._notification_task_cache:
            return self._notification_task_cache[obj.pk]

        task_pk = parse_qs(urlparse(obj.action_url or "").query).get("task", [None])[0]
        if task_pk and task_pk.isdigit():
            task = Task.objects.filter(pk=int(task_pk)).first()
            if task:
                self._notification_task_cache[obj.pk] = task
                return task

        # Older notifications did not include the task's database ID in their URL.
        task_name_match = re.search(r"'([^']+)'", obj.message or "")
        if not task_name_match:
            self._notification_task_cache[obj.pk] = None
            return None

        tasks = Task.objects.filter(task_name__iexact=task_name_match.group(1))
        if obj.recipient_employee_id:
            employee_id = obj.recipient_employee_id
            tasks = tasks.filter(
                Q(assigned_to_id=employee_id)
                | Q(assigned_by_employee_id=employee_id)
                | Q(created_by_employee_id=employee_id)
                | Q(assigned_to__belong_to_tl_id=employee_id)
            )
        task = tasks.order_by("-submitted_date", "-reviewed_date", "-id").first()
        self._notification_task_cache[obj.pk] = task
        return task

    def get_sub_task_id(self, obj):
        task = self._get_notification_task(obj)
        return task.sub_task_id if task else None

    def get_task_id(self, obj):
        task = self._get_notification_task(obj)
        return task.task_id if task else None

    def get_task_db_id(self, obj):
        task = self._get_notification_task(obj)
        return task.pk if task else None

    def get_is_task_in_user_workspace(self, obj):
        task = self._get_notification_task(obj)
        if not task:
            return True
        if obj.recipient_employee_id:
            emp = obj.recipient_employee
            if (
                task.assigned_to_id == emp.id
                or task.created_by_employee_id == emp.id
                or task.assigned_by_employee_id == emp.id
            ):
                return True
            is_tl = (emp.role or "").strip().lower() in {"tl", "team lead"}
            return bool(is_tl and task.assigned_to_id and task.assigned_to.belong_to_tl_id == emp.id)
        if obj.recipient_admin_id:
            adm_id = obj.recipient_admin_id
            return (
                task.assigned_to_admin_id == adm_id
                or task.created_by_admin_id == adm_id
                or task.assigned_by_admin_id == adm_id
            )
        return False

    def get_action_url(self, obj):
        task = self._get_notification_task(obj)
        if not task:
            return obj.action_url

        saved_url = obj.action_url or ""
        if "/employee/departments" in saved_url or "activity=request" in saved_url:
            return saved_url
        is_team_context = "/employee/team_tasks" in saved_url
        is_recurring_context = "/employee/recurring_tasks" in saved_url

        if task.task_status == Task.Status.COMPLETED:
            tab = "completed"
        elif task.task_status == Task.Status.REWORK_NEEDED:
            tab = "list"
        elif task.task_status in (Task.Status.SUBMITTED, Task.Status.RESUBMITTED):
            if obj.recipient_admin_id:
                tab = "review"
            elif obj.recipient_employee_id and (obj.event_type == Notification.EventType.TASK_SUBMITTED):
                employee = obj.recipient_employee
                is_tl = (employee.role or "").strip().lower() in {"tl", "team lead"}
                is_reporter = task.assigned_by_employee_id == employee.id or task.created_by_employee_id == employee.id
                tab = "review" if is_tl and is_reporter else "submitted"
            else:
                tab = "submitted"
        else:
            tab = "list"

        task_query = f"tab={tab}&task={task.pk}"
        if obj.recipient_admin_id:
            return f"/admin/task_workspace?{task_query}"
        if obj.recipient_employee_id:
            if is_team_context:
                team_tab = "review" if tab in ("review", "submitted") else tab
                mode = "recurring" if task.recurring_source_id else "normal"
                return f"/employee/team_tasks?mode={mode}&tab={team_tab}&task={task.pk}"
            if is_recurring_context:
                return f"/employee/recurring_tasks?{task_query}"
            if tab == "review":
                return f"/employee/team_tasks?{task_query}"
            return f"/employee/normal_tasks?{task_query}"
        return obj.action_url


class TaskRequestSerializer(serializers.ModelSerializer):
    task_id_label = serializers.CharField(source="task.task_id", read_only=True)
    task_sub_task_id = serializers.CharField(source="task.sub_task_id", read_only=True)
    task_name = serializers.CharField(source="task.task_name", read_only=True)
    created_by_name = serializers.SerializerMethodField()
    created_by_role = serializers.SerializerMethodField()
    created_by_department = serializers.SerializerMethodField()
    recipient_name = serializers.SerializerMethodField()
    recipient_role = serializers.SerializerMethodField()
    attachment_url = serializers.SerializerMethodField()
    response_attachment_url = serializers.SerializerMethodField()
    attachments = serializers.SerializerMethodField()
    response_attachments = serializers.SerializerMethodField()
    history = serializers.SerializerMethodField()
    rework_count = serializers.SerializerMethodField()
    awaiting_response = serializers.SerializerMethodField()
    response_content = serializers.SerializerMethodField()
    responded_at = serializers.SerializerMethodField()

    class Meta:
        model = TaskRequest
        fields = [
            "id",
            "task",
            "task_id_label",
            "task_sub_task_id",
            "task_name",
            "created_by_admin",
            "created_by_employee",
            "created_by_name",
            "created_by_role",
            "created_by_department",
            "recipient_department",
            "recipient_admin",
            "recipient_employee",
            "recipient_name",
            "recipient_role",
            "content",
            "attachment_name",
            "attachment_size",
            "attachment_url",
            "attachments",
            "response_content",
            "response_attachment_name",
            "response_attachment_size",
            "response_attachment_url",
            "response_attachments",
            "history",
            "rework_count",
            "awaiting_response",
            "responded_at",
            "decision_status",
            "rejection_reason",
            "decided_by_employee",
            "decided_by_admin",
            "decided_at",
            "created_at",
            "updated_at",
        ]

    def get_created_by_name(self, obj):
        return obj.created_by_name

    def get_created_by_role(self, obj):
        return obj.created_by_role

    def get_created_by_department(self, obj):
        return obj.created_by_department

    def get_recipient_name(self, obj):
        return obj.recipient_name

    def get_recipient_role(self, obj):
        return obj.recipient_role

    def _resolve_file_url(self, file_field):
        if not file_field:
            return ""
        import os
        from django.conf import settings
        local_path = os.path.join(settings.MEDIA_ROOT, file_field.name)
        if os.path.exists(local_path):
            return f"{settings.MEDIA_URL}{file_field.name}"
        try:
            return file_field.url
        except Exception:
            return f"{settings.MEDIA_URL}{file_field.name}"

    def _serialize_file_entry(self, obj, kind):
        import os
        entries = []
        for f_obj in obj.files.all():
            if f_obj.kind != kind or f_obj.round_id is not None:
                continue
            fname = f_obj.name or (os.path.basename(f_obj.file.name) if f_obj.file else "attachment")
            entries.append({
                "id": f_obj.id,
                "name": fname,
                "size": f_obj.size or 0,
                "url": self._resolve_file_url(f_obj.file),
                "is_legacy": False,
            })
        if not entries:
            if kind == TaskRequestAttachment.Kind.REQUEST and obj.attachment:
                fname = obj.attachment_name or os.path.basename(obj.attachment.name)
                entries.append({
                    "id": None,
                    "name": fname,
                    "size": obj.attachment_size or 0,
                    "url": self._resolve_file_url(obj.attachment),
                    "is_legacy": True,
                })
            elif kind == TaskRequestAttachment.Kind.RESPONSE and obj.response_attachment:
                fname = obj.response_attachment_name or os.path.basename(obj.response_attachment.name)
                entries.append({
                    "id": None,
                    "name": fname,
                    "size": obj.response_attachment_size or 0,
                    "url": self._resolve_file_url(obj.response_attachment),
                    "is_legacy": True,
                })
        return entries

    def get_attachments(self, obj):
        return self._serialize_file_entry(obj, TaskRequestAttachment.Kind.REQUEST)

    def get_response_attachments(self, obj):
        latest_round = obj.rounds.order_by("-round_number").first()
        if latest_round:
            return self._serialize_round_files(latest_round, TaskRequestAttachment.Kind.RESPONSE)
        return self._serialize_file_entry(obj, TaskRequestAttachment.Kind.RESPONSE)

    def _serialize_round_files(self, round_obj, kind):
        import os
        return [{
            "id": f_obj.id,
            "name": f_obj.name or (os.path.basename(f_obj.file.name) if f_obj.file else "attachment"),
            "size": f_obj.size or 0,
            "url": self._resolve_file_url(f_obj.file),
            "is_legacy": False,
        } for f_obj in round_obj.files.all() if f_obj.kind == kind]

    def get_history(self, obj):
        entries = [{
            "round_number": 0,
            "rework_content": "",
            "rework_attachments": [],
            "response_content": obj.response_content,
            "response_attachments": self._serialize_file_entry(obj, TaskRequestAttachment.Kind.RESPONSE),
            "responded_at": obj.responded_at,
        }]
        entries.extend([{
            "round_number": round_obj.round_number,
            "rework_content": round_obj.rework_content,
            "rework_attachments": self._serialize_round_files(round_obj, TaskRequestAttachment.Kind.REWORK),
            "response_content": round_obj.response_content,
            "response_attachments": self._serialize_round_files(round_obj, TaskRequestAttachment.Kind.RESPONSE),
            "responded_at": round_obj.responded_at,
        } for round_obj in obj.rounds.order_by("round_number")])
        return entries

    def get_rework_count(self, obj):
        return obj.rounds.count()

    def get_awaiting_response(self, obj):
        latest_round = obj.rounds.order_by("-round_number").first()
        if latest_round:
            return not bool(
                latest_round.response_content.strip()
                or latest_round.responded_at
                or latest_round.files.filter(kind=TaskRequestAttachment.Kind.RESPONSE).exists()
            )
        return not bool(
            obj.response_content.strip()
            or obj.responded_at
            or obj.files.filter(kind=TaskRequestAttachment.Kind.RESPONSE, round__isnull=True).exists()
            or obj.response_attachment
        )

    def get_response_content(self, obj):
        latest_round = obj.rounds.order_by("-round_number").first()
        return latest_round.response_content if latest_round else obj.response_content

    def get_responded_at(self, obj):
        latest_round = obj.rounds.order_by("-round_number").first()
        return latest_round.responded_at if latest_round else obj.responded_at

    def get_attachment_url(self, obj):
        return self._resolve_file_url(obj.attachment)

    def get_response_attachment_url(self, obj):
        return self._resolve_file_url(obj.response_attachment)
