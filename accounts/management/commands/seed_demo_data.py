from datetime import timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from accounts.models import Department, Employee
from tasks.models import RecurringTaskDefinition, Task


DEPARTMENTS = [
    "Product & Technology",
    "Sales",
    "Design",
    "HR",
    "SEO",
    "Operations",
    "Video/Content",
]

EMPLOYEES = [
    {"name": "Uma", "email": "uma@gmail.com", "role": "Full Stack Developer"},
    {"name": "Charulatha", "email": "charulatha@gmail.com", "role": "Backend Developer"},
    {"name": "Arun Kumar", "email": "arun@gmail.com", "role": "AI Developer"},
    {"name": "Karthick", "email": "karthick@gmail.com", "role": "Frontend Developer"},
    {"name": "Yogesh Kumar", "email": "yogesh@gmail.com", "role": "TL"},
]

NORMAL_TASKS = [
    "Review product requirements",
    "Update application interface",
    "Implement requested feature",
    "Write unit test coverage",
    "Review open pull requests",
    "Resolve reported defects",
    "Update technical documentation",
    "Check deployment readiness",
    "Verify cross-browser behavior",
    "Prepare sprint progress report",
]

RECURRING_TASKS = [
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
]


class Command(BaseCommand):
    help = "Seed seven departments, five Product & Technology employees, and their demo tasks."

    @transaction.atomic
    def handle(self, *args, **options):
        for name in DEPARTMENTS:
            Department.objects.get_or_create(name=name)

        today = timezone.localdate()
        employees = []
        for data in EMPLOYEES:
            employee, created = Employee.objects.get_or_create(
                email=data["email"],
                defaults={
                    "name": data["name"],
                    "department": "Product & Technology",
                    "role": data["role"],
                },
            )
            # Keep this demo seed correct if it is re-run after earlier seed data.
            changed = employee.department != "Product & Technology"
            employee.department = "Product & Technology"
            if changed:
                employee.save(update_fields=["department"])
            if created:
                employee.set_password("ChangeMe@123")
                employee.save(update_fields=["password"])
            employees.append(employee)

        for employee in employees:
            for index, title in enumerate(NORMAL_TASKS, start=1):
                task_name = f"{title} — {employee.name}"
                Task.objects.get_or_create(
                    assigned_to=employee,
                    task_name=task_name,
                    recurring_source=None,
                    defaults={
                        "department": "Product & Technology",
                        "project_name": "Product & Technology",
                        "task_details": f"Demo normal task {index} for {employee.name}.",
                        "priority": (Task.Priority.LOW, Task.Priority.MEDIUM, Task.Priority.HIGH)[index % 3],
                        "start_date": today,
                        "due_date": today + timedelta(days=index + 2),
                        "allotted_time": Decimal("2.00"),
                        "task_status": Task.Status.NOT_STARTED,
                    },
                )

            for index, title in enumerate(RECURRING_TASKS, start=1):
                task_name = f"{title} — {employee.name}"
                definition, _ = RecurringTaskDefinition.objects.get_or_create(
                    assigned_to=employee,
                    task_name=task_name,
                    defaults={
                        "project_name": "Product & Technology",
                        "department": "Product & Technology",
                        "task_details": f"Daily recurring demo task {index} for {employee.name}.",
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
                # Create today's occurrence so the recurring tasks appear immediately.
                Task.objects.get_or_create(
                    recurring_source=definition,
                    generated_for_date=today,
                    defaults={
                        "department": "Product & Technology",
                        "project_name": "Product & Technology",
                        "task_name": definition.task_name,
                        "task_details": definition.task_details,
                        "assigned_to": employee,
                        "priority": definition.priority,
                        "allotted_time": definition.allotted_time,
                        "start_date": today,
                        "due_date": today,
                        "task_status": Task.Status.NOT_STARTED,
                    },
                )

        self.stdout.write(self.style.SUCCESS(
            f"Seeded {Department.objects.count()} departments, {len(employees)} Product & Technology employees, "
            f"{Task.objects.filter(recurring_source__isnull=True).count()} normal tasks, and "
            f"{Task.objects.filter(recurring_source__isnull=False).count()} recurring occurrences."
        ))
        self.stdout.write("Employee login password: ChangeMe@123")
