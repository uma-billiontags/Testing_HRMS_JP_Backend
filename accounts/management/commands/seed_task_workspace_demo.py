from datetime import timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from accounts.models import Admin, Employee
from tasks.models import RecurringTaskDefinition, Task


NORMAL_TITLES = [
    "Review product requirements",
    "Update application interface",
    "Implement dashboard improvements",
    "Write automated test coverage",
    "Review open pull requests",
    "Resolve reported defects",
    "Update technical documentation",
    "Check deployment readiness",
    "Verify cross-browser behavior",
    "Prepare sprint progress report",
    "Improve employee directory search",
    "Audit user access permissions",
    "Optimize task list performance",
    "Review onboarding workflow",
    "Update API response handling",
    "Validate attendance calculations",
    "Refine notification messages",
    "Check mobile layout behavior",
    "Document release changes",
    "Prepare next sprint backlog",
]

RECURRING_TITLES = [
    "Review daily support queue",
    "Check application health",
    "Review open bug reports",
    "Check deployment pipeline",
    "Update daily team progress",
    "Review pending code changes",
    "Check monitoring alerts",
    "Verify backup status",
    "Review product feedback",
    "Prepare daily handoff notes",
    "Check failed background jobs",
    "Review new access requests",
    "Check attendance exceptions",
    "Review overdue work items",
    "Update project status notes",
    "Check API error reports",
    "Review customer escalations",
    "Verify scheduled jobs",
    "Check release readiness",
    "Send daily progress update",
]

STATUSES = [
    Task.Status.COMPLETED,
    Task.Status.COMPLETED,
    Task.Status.SUBMITTED,
    Task.Status.SUBMITTED,
    Task.Status.RESUBMITTED,
    Task.Status.IN_PROGRESS,
    Task.Status.IN_PROGRESS,
    Task.Status.REWORK_NEEDED,
    Task.Status.PAUSED,
    Task.Status.ON_HOLD,
    *([Task.Status.NOT_STARTED] * 10),
]


class Command(BaseCommand):
    help = "Create repeatable task workspace demo data for Uma, Sudhagar, and TL Yogesh."

    @transaction.atomic
    def handle(self, *args, **options):
        admin = Admin.objects.filter(name__iexact="Divya", is_active=True).first()
        yogesh = Employee.objects.filter(email__iexact="yogesh@gmail.com", is_active=True).first()
        uma = Employee.objects.filter(email__iexact="uma@gmail.com", is_active=True).first()
        sudhagar = Employee.objects.filter(email__iexact="sudha@gmail.com", is_active=True).first()

        missing = [
            label for label, value in (
                ("Admin Divya", admin),
                ("TL Yogesh (yogesh@gmail.com)", yogesh),
                ("Uma (uma@gmail.com)", uma),
                ("Sudhagar (sudha@gmail.com)", sudhagar),
            ) if value is None
        ]
        if missing:
            raise CommandError("Required demo accounts were not found: " + ", ".join(missing))

        today = timezone.localdate()
        members = (uma, sudhagar, yogesh)
        created_normal = created_occurrences = created_backlog = 0

        for employee in members:
            employee.department = "Product & Technology"
            if employee.pk == yogesh.pk:
                employee.role = "TL"
                employee.belong_to_admin = admin
                employee.belong_to_tl = None
            else:
                employee.belong_to_admin = None
                employee.belong_to_tl = yogesh
            employee.save(update_fields=["department", "belong_to_admin", "belong_to_tl", "role"])

            for index, title in enumerate(NORMAL_TITLES):
                task_name = f"UI Demo {title} — {employee.name}"
                task, created = Task.objects.get_or_create(
                    assigned_to=employee,
                    task_name=task_name,
                    recurring_source=None,
                    defaults={
                        "department": "Product & Technology",
                        "project_name": "HRMS UI Demo",
                        "task_details": f"Sample task {index + 1} of 20 for the task workspace UI.",
                        "assigned_by_admin": admin,
                        "created_by_admin": admin,
                        "priority": (Task.Priority.LOW, Task.Priority.MEDIUM, Task.Priority.HIGH)[index % 3],
                        "start_date": today + timedelta(days=index - 5),
                        "due_date": today + timedelta(days=index - 2),
                        "allotted_time": Decimal("2.00"),
                        "task_status": STATUSES[index],
                        "submitted_date": timezone.now() if STATUSES[index] in {Task.Status.SUBMITTED, Task.Status.RESUBMITTED, Task.Status.COMPLETED} else None,
                        "employee_remarks": "Demo submission for the review queue." if STATUSES[index] in {Task.Status.SUBMITTED, Task.Status.RESUBMITTED} else "",
                        "task_sheet_link": "https://example.com/demo-task" if STATUSES[index] in {Task.Status.SUBMITTED, Task.Status.RESUBMITTED} else "",
                        "reviewed_by_admin": admin if STATUSES[index] == Task.Status.COMPLETED else None,
                        "reviewed_date": timezone.now() if STATUSES[index] == Task.Status.COMPLETED else None,
                        "quality_of_task": Task.Quality.GOOD if STATUSES[index] == Task.Status.COMPLETED else "",
                        "rating": 4 if STATUSES[index] == Task.Status.COMPLETED else None,
                        "admin_remarks": "Approved for UI demo." if STATUSES[index] == Task.Status.COMPLETED else "",
                    },
                )
                created_normal += int(created)
                if not created:
                    # Keep demo dates and reporter consistent when the command is rerun.
                    changed = []
                    start_date = today + timedelta(days=index - 5)
                    due_date = today + timedelta(days=index - 2)
                    if task.start_date != start_date:
                        task.start_date = start_date
                        changed.append("start_date")
                    if task.due_date != due_date:
                        task.due_date = due_date
                        changed.append("due_date")
                    if task.assigned_by_admin_id != admin.pk:
                        task.assigned_by_admin = admin
                        changed.append("assigned_by_admin")
                    if task.created_by_admin_id != admin.pk:
                        task.created_by_admin = admin
                        changed.append("created_by_admin")
                    if changed:
                        task.save(update_fields=changed)

            for index, title in enumerate(RECURRING_TITLES):
                task_name = f"UI Demo {title} — {employee.name}"
                definition, _ = RecurringTaskDefinition.objects.get_or_create(
                    assigned_to=employee,
                    task_name=task_name,
                    defaults={
                        "project_name": "HRMS UI Demo",
                        "department": "Product & Technology",
                        "task_details": f"Sample recurring task {index + 1} of 20 for the task workspace UI.",
                        "assigned_by_admin": admin,
                        "priority": Task.Priority.MEDIUM,
                        "allotted_time": Decimal("1.00"),
                        "frequency": RecurringTaskDefinition.Frequency.DAILY,
                        "weekdays": list(range(7)),
                        "excluded_dates": [],
                        "start_date": today,
                        "end_date": None,
                        "is_active": True,
                    },
                )
                occurrence, created = Task.objects.get_or_create(
                    recurring_source=definition,
                    generated_for_date=today,
                    defaults={
                        "department": "Product & Technology",
                        "project_name": "HRMS UI Demo",
                        "task_name": task_name,
                        "task_details": definition.task_details,
                        "assigned_to": employee,
                        "assigned_by_admin": admin,
                        "created_by_admin": admin,
                        "priority": definition.priority,
                        "allotted_time": definition.allotted_time,
                        "start_date": today,
                        "due_date": today,
                        "task_status": STATUSES[index],
                        "submitted_date": timezone.now() if STATUSES[index] in {Task.Status.SUBMITTED, Task.Status.RESUBMITTED, Task.Status.COMPLETED} else None,
                        "employee_remarks": "Demo submission for the review queue." if STATUSES[index] in {Task.Status.SUBMITTED, Task.Status.RESUBMITTED} else "",
                        "task_sheet_link": "https://example.com/demo-task" if STATUSES[index] in {Task.Status.SUBMITTED, Task.Status.RESUBMITTED} else "",
                        "reviewed_by_admin": admin if STATUSES[index] == Task.Status.COMPLETED else None,
                        "reviewed_date": timezone.now() if STATUSES[index] == Task.Status.COMPLETED else None,
                        "quality_of_task": Task.Quality.GOOD if STATUSES[index] == Task.Status.COMPLETED else "",
                        "rating": 4 if STATUSES[index] == Task.Status.COMPLETED else None,
                    },
                )
                created_occurrences += int(created)
                if definition.assigned_by_admin_id != admin.pk:
                    definition.assigned_by_admin = admin
                    definition.save(update_fields=["assigned_by_admin"])
                if not created and occurrence.assigned_by_admin_id != admin.pk:
                    occurrence.assigned_by_admin = admin
                    occurrence.created_by_admin = admin
                    occurrence.save(update_fields=["assigned_by_admin", "created_by_admin"])

        # A few unassigned items make the senior officer's Backlog view meaningful.
        for index in range(6):
            _, created = Task.objects.get_or_create(
                task_name=f"UI Demo Backlog Item {index + 1}",
                assigned_to__isnull=True,
                recurring_source=None,
                defaults={
                    "project_name": "HRMS UI Demo",
                    "department": "Product & Technology",
                    "task_details": "Unassigned demo item for the backlog view.",
                    "assigned_by_admin": admin,
                    "created_by_admin": admin,
                    "priority": (Task.Priority.LOW, Task.Priority.MEDIUM, Task.Priority.HIGH)[index % 3],
                    "start_date": today,
                    "due_date": today + timedelta(days=index + 1),
                    "allotted_time": Decimal("1.00"),
                    "task_status": Task.Status.NOT_STARTED,
                },
            )
            created_backlog += int(created)

        self.stdout.write(self.style.SUCCESS(
            "Task workspace demo data is ready: 20 normal tasks and 20 recurring tasks per member "
            f"for Uma, Sudhagar, and TL Yogesh; Admin Divya is the reporter. "
            f"Created now: {created_normal} normal tasks, {created_occurrences} recurring occurrences, "
            f"and {created_backlog} backlog items."
        ))
