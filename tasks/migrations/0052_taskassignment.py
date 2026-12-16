from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0009_employee_team_lead_slot_and_more"),
        ("tasks", "0051_delete_correctionrequest"),
    ]

    operations = [
        migrations.CreateModel(
            name="TaskAssignment",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("allotted_time", models.DecimalField(decimal_places=2, help_text="This assignee's allotted time in hours", max_digits=8)),
                ("status", models.CharField(choices=[("not_started", "Assigned / Not Started"), ("in_progress", "In Progress"), ("paused", "Paused"), ("submitted", "Submitted"), ("rework_needed", "Rework Needed"), ("resubmitted", "Resubmitted"), ("completed", "Completed")], db_index=True, default="not_started", max_length=20)),
                ("total_time_taken", models.DecimalField(decimal_places=2, default=0, max_digits=6)),
                ("task_sheet_link", models.TextField(blank=True)),
                ("employee_remarks", models.TextField(blank=True)),
                ("submitted_date", models.DateTimeField(blank=True, null=True)),
                ("quality_of_task", models.CharField(blank=True, max_length=25)),
                ("rating", models.PositiveSmallIntegerField(blank=True, null=True)),
                ("reviewer_remarks", models.TextField(blank=True)),
                ("reviewed_date", models.DateTimeField(blank=True, null=True)),
                ("rework_count", models.PositiveIntegerField(default=0)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("admin", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="task_assignments", to="accounts.admin")),
                ("employee", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="task_assignments", to="accounts.employee")),
                ("task", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="assignments", to="tasks.task")),
            ],
            options={"ordering": ["id"]},
        ),
        migrations.AddConstraint(
            model_name="taskassignment",
            constraint=models.CheckConstraint(condition=models.Q(models.Q(("admin__isnull", True), ("employee__isnull", False)), models.Q(("admin__isnull", False), ("employee__isnull", True)), _connector="OR"), name="task_assignment_exactly_one_assignee"),
        ),
        migrations.AddConstraint(
            model_name="taskassignment",
            constraint=models.UniqueConstraint(condition=models.Q(("employee__isnull", False)), fields=("task", "employee"), name="unique_employee_task_assignment"),
        ),
        migrations.AddConstraint(
            model_name="taskassignment",
            constraint=models.UniqueConstraint(condition=models.Q(("admin__isnull", False)), fields=("task", "admin"), name="unique_admin_task_assignment"),
        ),
    ]
