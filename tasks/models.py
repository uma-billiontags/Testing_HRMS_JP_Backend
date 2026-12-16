# tasks/models.py

# library listed
from django.db import models
from django.utils import timezone
from accounts.models import Admin, Employee
from .activity import ActivityLog


import re

def get_department_prefix(department_name: str) -> str:
    """
    Computes prefix from department name:
      - Single word: First letter only ('Finance' -> 'F', 'Campaign' -> 'C')
      - Multi-word: First letter of each word ('Creative Design' -> 'CD', 'Finance & Compliance' -> 'FC')
    """
    if not department_name:
        return "GEN"

    # Extract all alphanumeric words, ignoring '&', '-', '/', etc.
    words = re.findall(r'[A-Za-z0-9]+', department_name)
    meaningful = [w for w in words if w.lower() not in ('and', 'of', 'the')]
    if not meaningful:
        meaningful = words

    if len(meaningful) >= 2:
        # Multi-word: take first letter of each word (e.g. CD, BD, FC)
        return "".join(w[0].upper() for w in meaningful)
    
    # Single-word: take ONLY the 1st letter (e.g. 'Finance' -> 'F', 'Campaign' -> 'C')
    return meaningful[0][0].upper()


class Task(models.Model):
    class DepartmentRequestStatus(models.TextChoices):
        NOT_REQUESTED = "not_requested", "Not Requested"
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    class Priority(models.TextChoices):
        LOW = "low", "Low"
        MEDIUM = "medium", "Medium"
        HIGH = "high", "High"

    class Status(models.TextChoices):
        NOT_STARTED = "not_started", "Assigned / Not Started"
        IN_PROGRESS = "in_progress", "In Progress"
        PAUSED = "paused", "Paused"
        SUBMITTED = "submitted", "Submitted"
        REWORK_NEEDED = "rework_needed", "Rework Needed"
        RESUBMITTED = "resubmitted", "Resubmitted"
        COMPLETED = "completed", "Completed"
        ON_HOLD = "on_hold", "On Hold"
        CANCELLED = "cancelled", "Cancelled"

    class Quality(models.TextChoices):
        EXCELLENT = "excellent", "Excellent"
        GOOD = "good", "Good"
        SATISFACTORY = "satisfactory", "Satisfactory"
        BELOW_EXPECTATIONS = "below_expectations", "Below Expectations"
        UNSATISFACTORY = "unsatisfactory", "Unsatisfactory"

    # ── System-generated identifier, e.g. "TASK-001" ──────────────────────
    task_id = models.CharField(max_length=20, unique=True, editable=False, blank=True)
    
    # ── NEW: Department-specific sub task id (e.g. F-1, PT-1) ───────────
    sub_task_id = models.CharField(max_length=30, blank=True, null=True, db_index=True)
    
    department = models.CharField(max_length=100, blank=True)

    # ── Admin fields (set when creating/editing the task) ─────────────────
    project_name = models.CharField(max_length=255, blank=True)   # ← NEW
    task_name = models.CharField(max_length=255)
    task_details = models.TextField(blank=True)
    assigned_to = models.ForeignKey(
        Employee, on_delete=models.PROTECT, related_name="assigned_tasks",
        null=True, blank=True,
    )
    
    # NEW — set when a TL assigns this task to an Admin instead of an Employee.
    # Exactly one of assigned_to / assigned_to_admin is set once the task is assigned.
    assigned_to_admin = models.ForeignKey(
        Admin, on_delete=models.PROTECT, related_name="assigned_tasks_as_admin",
        null=True, blank=True,
    )
    
    assigned_by_admin = models.ForeignKey(
        Admin, null=True, blank=True, on_delete=models.PROTECT, related_name="tasks_created"
    )
    assigned_by_employee = models.ForeignKey(
        Employee, null=True, blank=True, on_delete=models.PROTECT, related_name="tasks_created_as_tl",
        help_text="Set when a TL creates the task instead of an Admin.",
    )
    created_by_admin = models.ForeignKey(
        Admin, null=True, blank=True, on_delete=models.SET_NULL, related_name="tasks_authored",
    )
    created_by_employee = models.ForeignKey(
        Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="tasks_authored_as_employee",
    )
    department_request_status = models.CharField(
        max_length=20,
        choices=DepartmentRequestStatus.choices,
        default=DepartmentRequestStatus.NOT_REQUESTED,
        db_index=True,
    )
    department_request_decided_by = models.ForeignKey(
        Employee, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="department_requests_decided",
    )
    department_request_recipient = models.ForeignKey(
        Employee, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="department_requests_received",
    )
    department_request_decided_at = models.DateTimeField(null=True, blank=True)
    
    priority = models.CharField(max_length=10, choices=Priority.choices, default=Priority.MEDIUM)
    start_date = models.DateField(null=True, blank=True, help_text="Date when task becomes active")  # <-- ADD THIS
    assigned_date = models.DateField(auto_now_add=True)
    due_date = models.DateField(null=True, blank=True)
    due_time = models.TimeField(null=True, blank=True, help_text="Deadline time (e.g. 15:00:00)")

    allotted_time = models.DecimalField(
        max_digits=8, decimal_places=2, null=True, blank=True,
        help_text="Allotted time in hours",
    )

    # ── System-tracked status & timer totals ───────────────────────────────
    task_status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.NOT_STARTED
    )
    total_time_taken = models.DecimalField(
        max_digits=6, decimal_places=2, default=0,
        help_text="Sum of all closed TimerSession durations, in hours",
    )
    remaining_or_over_time = models.DecimalField(
        max_digits=6, decimal_places=2, default=0,
        help_text="allotted_time - total_time_taken. Negative = over time.",
    )

    # ── Submission fields (filled by employee at Stop/Submit) ─────────────
    task_sheet_link = models.TextField(blank=True, help_text="Stored as-is, no URL validation")
    employee_remarks = models.TextField(blank=True)
    submitted_date = models.DateTimeField(null=True, blank=True)

    # ── Review fields (filled by admin) ────────────────────────────────────
    quality_of_task = models.CharField(
        max_length=25, choices=Quality.choices, blank=True
    )
    rating = models.PositiveSmallIntegerField(null=True, blank=True)  # 1–5
    admin_remarks = models.TextField(blank=True)
    reviewed_date = models.DateTimeField(null=True, blank=True)
    rework_count = models.PositiveIntegerField(default=0)
    
    cancel_reason = models.TextField(blank=True, default="")

    # ── Bookkeeping ─────────────────────────────────────────────────────────
    last_activity = models.DateTimeField(auto_now=True)
    
    status_before_hold = models.CharField(max_length=20, blank=True) # Add this

    # ── Task Creation Attachments ──────────────────────────────────────────
    task_creation_attachments = models.JSONField(
        default=list, blank=True,
        help_text="Stores metadata/URLs of attachments added during task creation/editing",
    )
    
    # ── Recurring-task linkage ──────────────────────────────────────────
    recurring_source = models.ForeignKey(
        "RecurringTaskDefinition", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="generated_tasks",
    )
    generated_for_date = models.DateField(
        null=True, blank=True,
        help_text="Which calendar day this occurrence belongs to. Only set for recurring-generated tasks.",
    )

    # Sequential inter-team workflow linkage. Each step remains a normal Task
    # row so it continues to use the existing timer, proof, attachment and review flows.
    inter_team_workflow = models.ForeignKey(
        "InterTeamWorkflow", null=True, blank=True, on_delete=models.CASCADE,
        related_name="steps",
    )
    inter_team_sequence = models.PositiveSmallIntegerField(null=True, blank=True)
    inter_team_is_active = models.BooleanField(default=False, db_index=True)
    
    reviewed_by_admin = models.ForeignKey(
        Admin, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="tasks_reviewed", help_text="Set when an Admin approved this task.",
    )
    reviewed_by_employee = models.ForeignKey(
        Employee, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="tasks_reviewed_as_tl", help_text="Set when a TL approved this task.",
    )

    class Meta:
        ordering = ["-assigned_date", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["recurring_source", "generated_for_date"],
                condition=models.Q(recurring_source__isnull=False),
                name="one_task_per_recurring_def_per_day",
            )
        ]

    class Meta:
        ordering = ["-assigned_date", "-id"]

    def __str__(self):
        return f"{self.task_id} — {self.task_name}"

    # def save(self, *args, **kwargs):
    #     is_new = self._state.adding
    #     super().save(*args, **kwargs)
    #     if is_new and not self.task_id:
    #         self.task_id = f"TASK-{self.pk:03d}"
    #         super().save(update_fields=["task_id"])
    
    def save(self, *args, **kwargs):
        is_new = self._state.adding
        super().save(*args, **kwargs)

        update_fields = []

        # Separate monotonically increasing IDs for normal and generated recurring tasks.
        if not self.task_id:
            id_prefix = "RTASK" if self.recurring_source_id else "NTASK"
            existing_ids = Task.objects.filter(task_id__startswith=f"{id_prefix}-").values_list("task_id", flat=True)
            highest_id = 0
            for existing_id in existing_ids:
                match = re.fullmatch(rf"{id_prefix}-(\d+)", existing_id)
                if match:
                    highest_id = max(highest_id, int(match.group(1)))
            self.task_id = f"{id_prefix}-{highest_id + 1}"
            update_fields.append("task_id")

        # Admin tasks must have no department
        if self.assigned_to_admin_id and self.department:
            self.department = ""
            update_fields.append("department")

        # 2. Capture department from assigned employee (if employee task)
        if not self.department and self.assigned_to and self.assigned_to.department:
            self.department = self.assigned_to.department
            update_fields.append("department")

        # 3. Prefix sub-task IDs by task mode (NPA-1 for normal, RPA-1 for recurring).
        if not self.sub_task_id:
            prefix = None

            # IF assigned to Admin -> Prefix is "ADMIN"
            if self.assigned_to_admin_id:
                prefix = "ADMIN"
            # IF assigned to Employee with department -> Prefix from department
            elif self.department:
                prefix = get_department_prefix(self.department)

            if prefix:
                prefix = f"{'R' if self.recurring_source_id else 'N'}{prefix}"
                # Normal and recurring tasks have independent department sequences.
                task_type_qs = Task.objects.filter(
                    recurring_source__isnull=self.recurring_source_id is None,
                    sub_task_id__startswith=f"{prefix}-",
                )
                last_task = (
                    task_type_qs
                    .exclude(pk=self.pk)
                    .order_by("-id")
                    .first()
                )

                next_num = 1
                if last_task and last_task.sub_task_id:
                    match = re.search(rf"^{re.escape(prefix)}-(\d+)$", last_task.sub_task_id)
                    if match:
                        next_num = int(match.group(1)) + 1

                self.sub_task_id = f"{prefix}-{next_num}"
                update_fields.append("sub_task_id")

        if update_fields:
            super().save(update_fields=update_fields)
            
    def recalc_total_time(self):
        """
        Total time = sum of every CLOSED session's duration, in hours.
        Called after any session is closed (Pause or Stop/Submit).
        """
        from decimal import Decimal, ROUND_HALF_UP

        total_seconds = (
            self.sessions.filter(end_time__isnull=False)
            .aggregate(total=models.Sum("duration_seconds"))
            .get("total") or 0
        )
        # Keep this as Decimal arithmetic throughout — allotted_time is a
        # DecimalField, and Decimal - float raises TypeError in Python.
        hours = (Decimal(total_seconds) / Decimal(3600)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        self.total_time_taken = hours
        if self.allotted_time is not None:
            self.remaining_or_over_time = self.allotted_time - hours
        self.save(update_fields=["total_time_taken", "remaining_or_over_time"])

    def sync_assignment_status(self):
        """Derive the shared task status from all individual assignee states."""
        if self.recurring_source_id is not None:
            return self.task_status
        assignments = list(self.assignments.all())
        if not assignments:
            return self.task_status

        statuses = [assignment.status for assignment in assignments]
        ready_statuses = {TaskAssignment.Status.SUBMITTED, TaskAssignment.Status.RESUBMITTED, TaskAssignment.Status.COMPLETED}
        if all(value == TaskAssignment.Status.COMPLETED for value in statuses):
            next_status = Task.Status.COMPLETED
        elif TaskAssignment.Status.REWORK_NEEDED in statuses:
            next_status = Task.Status.REWORK_NEEDED
        elif all(value in ready_statuses for value in statuses):
            next_status = Task.Status.RESUBMITTED if TaskAssignment.Status.RESUBMITTED in statuses else Task.Status.SUBMITTED
        elif TaskAssignment.Status.IN_PROGRESS in statuses:
            next_status = Task.Status.IN_PROGRESS
        elif TaskAssignment.Status.PAUSED in statuses:
            next_status = Task.Status.PAUSED
        else:
            next_status = Task.Status.NOT_STARTED

        latest_submission = max(
            (assignment.submitted_date for assignment in assignments if assignment.submitted_date),
            default=None,
        )
        max_rework_count = max((assignment.rework_count for assignment in assignments), default=0)
        update_fields = []
        if self.task_status != next_status:
            self.task_status = next_status
            update_fields.append("task_status")
        if self.submitted_date != latest_submission:
            self.submitted_date = latest_submission
            update_fields.append("submitted_date")
        if self.rework_count != max_rework_count:
            self.rework_count = max_rework_count
            update_fields.append("rework_count")
        if update_fields:
            self.save(update_fields=update_fields)
        return next_status
    
    @property
    def assigned_by_name(self):
        if self.assigned_by_admin_id:
            return self.assigned_by_admin.name
        if self.assigned_by_employee_id:
            return self.assigned_by_employee.name
        return None

    @property
    def created_by_role(self):
        if self.created_by_admin_id or (not self.created_by_employee_id and self.assigned_by_admin_id):
            return "admin"
        if self.created_by_employee_id or self.assigned_by_employee_id:
            return "tl"
        return None
    
    @property
    def assignee_name(self):
        if self.assigned_to_id:
            return self.assigned_to.name
        if self.assigned_to_admin_id:
            return self.assigned_to_admin.name
        if self.pk and self.recurring_source_id is None:
            names = [assignment.assignee_name for assignment in self.assignments.all() if assignment.assignee_name]
            if names:
                return ", ".join(names)
        return None
    
    @property
    def assignee_role(self):
        """'employee' | 'admin' | None — who this task is actually assigned to."""
        if self.assigned_to_id:
            return "employee"
        if self.assigned_to_admin_id:
            return "admin"
        if self.pk and self.recurring_source_id is None and self.assignments.exists():
            return "multiple"
        return None


class TaskAssignment(models.Model):
    """Per-person schedule and workflow data for a shared normal task."""

    class Status(models.TextChoices):
        NOT_STARTED = "not_started", "Assigned / Not Started"
        IN_PROGRESS = "in_progress", "In Progress"
        PAUSED = "paused", "Paused"
        SUBMITTED = "submitted", "Submitted"
        REWORK_NEEDED = "rework_needed", "Rework Needed"
        RESUBMITTED = "resubmitted", "Resubmitted"
        COMPLETED = "completed", "Completed"

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="assignments")
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, null=True, blank=True, related_name="task_assignments")
    admin = models.ForeignKey(Admin, on_delete=models.PROTECT, null=True, blank=True, related_name="task_assignments")
    allotted_time = models.DecimalField(max_digits=8, decimal_places=2, help_text="This assignee's allotted time in hours")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.NOT_STARTED, db_index=True)
    total_time_taken = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    task_sheet_link = models.TextField(blank=True)
    employee_remarks = models.TextField(blank=True)
    submitted_date = models.DateTimeField(null=True, blank=True)
    quality_of_task = models.CharField(max_length=25, blank=True)
    rating = models.PositiveSmallIntegerField(null=True, blank=True)
    reviewer_remarks = models.TextField(blank=True)
    reviewed_date = models.DateTimeField(null=True, blank=True)
    reviewed_by_admin = models.ForeignKey(Admin, null=True, blank=True, on_delete=models.SET_NULL, related_name="task_assignments_reviewed")
    reviewed_by_employee = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="task_assignments_reviewed_as_tl")
    rework_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.CheckConstraint(condition=(models.Q(employee__isnull=False, admin__isnull=True) | models.Q(employee__isnull=True, admin__isnull=False)), name="task_assignment_exactly_one_assignee"),
            models.UniqueConstraint(fields=["task", "employee"], condition=models.Q(employee__isnull=False), name="unique_employee_task_assignment"),
            models.UniqueConstraint(fields=["task", "admin"], condition=models.Q(admin__isnull=False), name="unique_admin_task_assignment"),
        ]

    @property
    def assignee_name(self):
        return self.employee.name if self.employee_id else self.admin.name if self.admin_id else ""

    @property
    def assignee_role(self):
        return "employee" if self.employee_id else "admin" if self.admin_id else None

    def __str__(self):
        return f"{self.task.task_id} ? {self.assignee_name}"

    def recalc_total_time(self):
        from decimal import Decimal, ROUND_HALF_UP
        sessions = self.task.sessions.filter(end_time__isnull=False)
        sessions = sessions.filter(employee_id=self.employee_id) if self.employee_id else sessions.filter(admin_id=self.admin_id)
        total_seconds = sessions.aggregate(total=models.Sum("duration_seconds")).get("total") or 0
        self.total_time_taken = (Decimal(total_seconds) / Decimal(3600)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        self.save(update_fields=["total_time_taken"])


class InterTeamWorkflow(models.Model):
    class Status(models.TextChoices):
        IN_PROGRESS = "in_progress", "In Progress"
        WAITING_APPROVAL = "waiting_approval", "Waiting for Department Approval"
        REWORK_NEEDED = "rework_needed", "Rework Needed"
        SUBMITTED = "submitted", "Submitted for Review"
        COMPLETED = "completed", "Completed"
        REJECTED = "rejected", "Rejected"

    project_name = models.CharField(max_length=255)
    department = models.CharField(max_length=100, blank=True)
    created_by_admin = models.ForeignKey(Admin, null=True, blank=True, on_delete=models.SET_NULL, related_name="inter_team_workflows_created")
    created_by_employee = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="inter_team_workflows_created")
    total_steps = models.PositiveSmallIntegerField()
    current_step = models.PositiveSmallIntegerField(default=1)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.IN_PROGRESS, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def workflow_id(self):
        return f"ITASK-{self.pk}" if self.pk else None

    def __str__(self):
        return f"{self.workflow_id} ? {self.project_name}"


class NormalTaskManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(recurring_source__isnull=True)


class NormalTask(Task):
    """Approach A: Dedicated Normal Task proxy model with project hierarchy."""
    objects = NormalTaskManager()

    class Meta:
        proxy = True
        verbose_name = "Normal Task"
        verbose_name_plural = "Normal Tasks"


class RecurringTaskManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(recurring_source__isnull=False)


class RecurringTask(Task):
    """Approach A: Dedicated Recurring Task proxy model for automated routines."""
    objects = RecurringTaskManager()

    class Meta:
        proxy = True
        verbose_name = "Recurring Task"
        verbose_name_plural = "Recurring Tasks"


class TaskAttachment(models.Model):
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="attachments")
    file = models.FileField(upload_to="task_attachments/%Y/%m/")
    uploaded_by = models.ForeignKey(Employee, on_delete=models.SET_NULL, null=True, blank=True)
    uploaded_by_admin = models.ForeignKey(Admin, on_delete=models.SET_NULL, null=True, blank=True)  # NEW
    uploaded_at = models.DateTimeField(auto_now_add=True)
    is_creation_attachment = models.BooleanField(default=False)

    class Meta:
        ordering = ["uploaded_at"]
        
class TimerSession(models.Model):
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="sessions")
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="timer_sessions", null=True, blank=True)
    admin = models.ForeignKey(Admin, on_delete=models.PROTECT, related_name="timer_sessions_as_admin", null=True, blank=True)
    start_time = models.DateTimeField(auto_now_add=True)
    end_time = models.DateTimeField(null=True, blank=True)
    duration_seconds = models.PositiveIntegerField(null=True, blank=True)
    is_rework_session = models.BooleanField(default=False)

    class Meta:
        ordering = ["-start_time"]
        constraints = [
            models.CheckConstraint(
                condition=(   # ← was `check=` — renamed in Django 5.1+
                    models.Q(employee__isnull=False, admin__isnull=True) |
                    models.Q(employee__isnull=True, admin__isnull=False)
                ),
                name="timer_session_exactly_one_actor",
            )
        ]

    def close(self):
        self.end_time = timezone.now()
        self.duration_seconds = int((self.end_time - self.start_time).total_seconds())
        self.save(update_fields=["end_time", "duration_seconds"])


class TaskPauseLog(models.Model):
    class PauseType(models.TextChoices):
        BREAK = "break", "Break"
        ANOTHER_REASON = "another_reason", "Another Reason"

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="pause_logs")
    employee = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="pause_logs")
    admin = models.ForeignKey(Admin, null=True, blank=True, on_delete=models.SET_NULL, related_name="pause_logs_as_admin")

    pause_type = models.CharField(max_length=20, choices=PauseType.choices, default=PauseType.BREAK)
    break_option = models.CharField(max_length=50, blank=True)  # "15_mins", "30_mins"
    break_duration_minutes = models.PositiveIntegerField(null=True, blank=True)  # 15 or 30
    reason = models.TextField(blank=True)

    start_time = models.DateTimeField(auto_now_add=True)
    end_time = models.DateTimeField(null=True, blank=True)
    duration_seconds = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["-start_time"]

    def close(self):
        self.end_time = timezone.now()
        self.duration_seconds = int((self.end_time - self.start_time).total_seconds())
        self.save(update_fields=["end_time", "duration_seconds"])
        
#--------------------New-------------------------------
# tasks/models.py — add this model
class TaskProject(models.Model):
    class Mode(models.TextChoices):
        NORMAL = "normal", "Normal"
        RECURRING = "recurring", "Recurring"

    project_name = models.CharField(max_length=255)
    department = models.CharField(max_length=100)
    mode = models.CharField(max_length=10, choices=Mode.choices, default=Mode.NORMAL)
    created_by_admin = models.ForeignKey(
        Admin, null=True, blank=True, on_delete=models.SET_NULL, related_name="task_projects_created",
    )
    created_by_employee = models.ForeignKey(
        Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="task_projects_created_as_employee",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["project_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["project_name", "department", "mode"],
                name="unique_task_project_department_mode",
            ),
        ]

    def __str__(self):
        return f"{self.project_name} ({self.department}, {self.mode})"
    

# tasks/models.py — ADD to the existing file (keep everything else as-is)

class RecurringTaskDefinition(models.Model):
    """
    The RULE, not the task itself. Each active day in [start_date, end_date]
    spawns its own independent Task row (see Task.recurring_source below) —
    this table never gets a task_status, timer, or review of its own.
    """
    class Frequency(models.TextChoices):
        DAILY = "daily", "Daily"   # room to add WEEKLY/WEEKDAYS_ONLY later

    project_name = models.CharField(max_length=255, blank=True)   # NEW
    department = models.CharField(max_length=100, blank=True)
    task_name = models.CharField(max_length=255)
    task_details = models.TextField(blank=True)
    
    # CHANGED — now optional; exactly one of these two is set (mirrors Task).
    assigned_to = models.ForeignKey(
        Employee, on_delete=models.PROTECT, related_name="recurring_task_definitions",
        null=True, blank=True,
    )
    # NEW
    assigned_to_admin = models.ForeignKey(
        Admin, on_delete=models.PROTECT, related_name="recurring_task_definitions_as_admin",
        null=True, blank=True,
    )
    
    priority = models.CharField(max_length=10, choices=Task.Priority.choices, default=Task.Priority.MEDIUM)
    allotted_time = models.DecimalField(max_digits=8, decimal_places=2)

    frequency = models.CharField(max_length=10, choices=Frequency.choices, default=Frequency.DAILY)
    weekdays = models.JSONField(
        default=list,
        help_text="Python weekday ints this task should run on: Mon=0 ... Sun=6",
    )   
    
    # ADD THIS FIELD:
    excluded_dates = models.JSONField(
        default=list,
        blank=True,
        help_text="List of ISO date strings (YYYY-MM-DD) to skip/exclude from generation",
    )
     
    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)  # blank = runs until manually stopped

    assigned_by_admin = models.ForeignKey(
        Admin, null=True, blank=True, on_delete=models.PROTECT, related_name="recurring_created"
    )
    assigned_by_employee = models.ForeignKey(
        Employee, null=True, blank=True, on_delete=models.PROTECT, related_name="recurring_created_as_tl"
    )
    created_by_admin = models.ForeignKey(
        Admin, null=True, blank=True, on_delete=models.SET_NULL, related_name="recurring_definitions_created"
    )
    created_by_employee = models.ForeignKey(
        Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="recurring_definitions_created_as_employee"
    )

    is_active = models.BooleanField(default=True)  # admin can stop future generation without deleting history
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.task_name} (daily, {self.start_date} → {self.end_date or 'ongoing'})"
    
     # NEW — mirrors Task.assignee_name / assignee_role
    @property
    def assignee_name(self):
        if self.assigned_to_id:
            return self.assigned_to.name
        if self.assigned_to_admin_id:
            return self.assigned_to_admin.name
        return None

    @property
    def assignee_role(self):
        if self.assigned_to_id:
            return "employee"
        if self.assigned_to_admin_id:
            return "admin"
        return None

class Notification(models.Model):
    class EventType(models.TextChoices):
        TASK_ASSIGNED = "task_assigned", "Task Assigned"
        TASK_SUBMITTED = "task_submitted", "Task Submitted"
        TASK_REWORK = "task_rework", "Task Rework Needed"
        TASK_APPROVED = "task_approved", "Task Approved"
        REQUEST_CREATED = "request_created", "Request Created"
        REQUEST_DECIDED = "request_decided", "Request Decided"
        REQUEST_APPROVED = "request_approved", "Request Approved"
        REQUEST_REJECTED = "request_rejected", "Request Rejected"
        DEADLINE_REMINDER = "deadline_reminder", "Deadline Reminder"
        GENERAL = "general", "General"

    recipient_employee = models.ForeignKey(
        Employee, null=True, blank=True, on_delete=models.CASCADE, related_name="notifications"
    )
    recipient_admin = models.ForeignKey(
        Admin, null=True, blank=True, on_delete=models.CASCADE, related_name="notifications_as_admin"
    )

    sender_name = models.CharField(max_length=150, blank=True, default="")
    title = models.CharField(max_length=200)
    message = models.TextField()
    event_type = models.CharField(max_length=30, choices=EventType.choices, default=EventType.GENERAL)

    action_url = models.CharField(max_length=255, blank=True, default="")
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        recipient = (
            self.recipient_employee.name
            if self.recipient_employee
            else (self.recipient_admin.name if self.recipient_admin else "Unknown")
        )
        return f"[{self.event_type}] to {recipient}: {self.title}"


class TaskRequest(models.Model):
    """
    Separate table for task-level requests sent from one user (Admin or Employee)
    to another user (Employee in a Department or Admin), with optional file attachment.
    """
    class DecisionStatus(models.TextChoices):
        PENDING = "pending", "Pending"
        ACCEPTED = "accepted", "Accepted"
        REJECTED = "rejected", "Rejected"

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="task_requests")

    created_by_admin = models.ForeignKey(
        Admin, null=True, blank=True, on_delete=models.SET_NULL, related_name="sent_task_requests_as_admin"
    )
    created_by_employee = models.ForeignKey(
        Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="sent_task_requests"
    )

    recipient_department = models.CharField(max_length=100, blank=True, default="")
    recipient_admin = models.ForeignKey(
        Admin, null=True, blank=True, on_delete=models.SET_NULL, related_name="received_task_requests_as_admin"
    )
    recipient_employee = models.ForeignKey(
        Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="received_task_requests"
    )

    decision_status = models.CharField(
        max_length=20, choices=DecisionStatus.choices, default=DecisionStatus.PENDING, db_index=True,
    )
    rejection_reason = models.TextField(blank=True, default="")
    decided_by_employee = models.ForeignKey(
        Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="task_requests_decided"
    )
    decided_by_admin = models.ForeignKey(
        Admin, null=True, blank=True, on_delete=models.SET_NULL, related_name="task_requests_decided"
    )
    decided_at = models.DateTimeField(null=True, blank=True)

    content = models.TextField()
    attachment = models.FileField(upload_to="task_request_attachments/%Y/%m/", null=True, blank=True)
    attachment_name = models.CharField(max_length=255, blank=True, default="")
    attachment_size = models.PositiveBigIntegerField(null=True, blank=True)

    # Receiver's requirement submission
    response_content = models.TextField(blank=True, default="")
    response_attachment = models.FileField(upload_to="task_request_responses/%Y/%m/", null=True, blank=True)
    response_attachment_name = models.CharField(max_length=255, blank=True, default="")
    response_attachment_size = models.PositiveBigIntegerField(null=True, blank=True)
    responded_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    @property
    def created_by_name(self):
        if self.created_by_employee_id:
            return self.created_by_employee.name
        if self.created_by_admin_id:
            return self.created_by_admin.name
        return "Unknown"

    @property
    def created_by_role(self):
        if self.created_by_employee_id:
            return "employee"
        if self.created_by_admin_id:
            return "admin"
        return None

    @property
    def created_by_department(self):
        if self.created_by_employee_id:
            return self.created_by_employee.department or ""
        if self.created_by_admin_id:
            return "Admin"
        return ""

    @property
    def recipient_name(self):
        if self.recipient_employee_id:
            return self.recipient_employee.name
        if self.recipient_admin_id:
            return self.recipient_admin.name
        return "Unknown"

    @property
    def recipient_role(self):
        if self.recipient_employee_id:
            return "employee"
        if self.recipient_admin_id:
            return "admin"
        return None

    def __str__(self):
        return f"Request on {self.task.task_id}: {self.created_by_name} -> {self.recipient_name}"


class TaskRequestRound(models.Model):
    """A preserved rework cycle and the recipient's response to it."""
    task_request = models.ForeignKey(TaskRequest, on_delete=models.CASCADE, related_name="rounds")
    round_number = models.PositiveIntegerField()
    rework_content = models.TextField()
    response_content = models.TextField(blank=True, default="")
    responded_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["round_number", "id"]
        constraints = [
            models.UniqueConstraint(fields=["task_request", "round_number"], name="unique_task_request_round")
        ]


class TaskRequestAttachment(models.Model):
    class Kind(models.TextChoices):
        REQUEST = "request", "Request Attachment"
        REWORK = "rework", "Rework Attachment"
        RESPONSE = "response", "Requirement Response Attachment"

    task_request = models.ForeignKey(
        TaskRequest, on_delete=models.CASCADE, related_name="files"
    )
    round = models.ForeignKey(
        TaskRequestRound, null=True, blank=True, on_delete=models.CASCADE, related_name="files"
    )
    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.REQUEST, db_index=True)
    file = models.FileField(upload_to="task_request_files/%Y/%m/")
    name = models.CharField(max_length=255, blank=True, default="")
    size = models.PositiveBigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"[{self.kind}] {self.name or self.file.name}"
