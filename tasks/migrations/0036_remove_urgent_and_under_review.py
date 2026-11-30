from django.db import migrations, models


def normalize_legacy_task_values(apps, schema_editor):
    Task = apps.get_model("tasks", "Task")
    RecurringTaskDefinition = apps.get_model("tasks", "RecurringTaskDefinition")
    database = schema_editor.connection.alias

    Task.objects.using(database).filter(task_status="under_review").update(task_status="submitted")
    Task.objects.using(database).filter(priority__in=["urgent", "critical", "highest"]).update(priority="high")
    RecurringTaskDefinition.objects.using(database).filter(priority__in=["urgent", "critical", "highest"]).update(priority="high")


class Migration(migrations.Migration):
    dependencies = [("tasks", "0035_recurring_definition_department")]

    operations = [
        migrations.RunPython(normalize_legacy_task_values, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="task",
            name="priority",
            field=models.CharField(
                choices=[("low", "Low"), ("medium", "Medium"), ("high", "High")],
                default="medium",
                max_length=10,
            ),
        ),
        migrations.AlterField(
            model_name="recurringtaskdefinition",
            name="priority",
            field=models.CharField(
                choices=[("low", "Low"), ("medium", "Medium"), ("high", "High")],
                default="medium",
                max_length=10,
            ),
        ),
        migrations.AlterField(
            model_name="task",
            name="task_status",
            field=models.CharField(
                choices=[
                    ("not_started", "Assigned / Not Started"),
                    ("in_progress", "In Progress"),
                    ("paused", "Paused"),
                    ("submitted", "Submitted"),
                    ("rework_needed", "Rework Needed"),
                    ("resubmitted", "Resubmitted"),
                    ("completed", "Completed"),
                    ("on_hold", "On Hold"),
                    ("cancelled", "Cancelled"),
                ],
                default="not_started",
                max_length=20,
            ),
        ),
    ]
