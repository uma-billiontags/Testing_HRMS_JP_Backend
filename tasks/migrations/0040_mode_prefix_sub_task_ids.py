from django.db import migrations
import re


def add_mode_prefix(apps, schema_editor):
    Task = apps.get_model("tasks", "Task")
    sequences = {}
    tasks = Task.objects.using(schema_editor.connection.alias).exclude(sub_task_id__isnull=True).exclude(sub_task_id="").order_by("pk")
    for task in tasks.iterator():
        match = re.fullmatch(r"(.+)-(\d+)", task.sub_task_id)
        if not match:
            continue
        old_prefix, _number = match.groups()
        mode_prefix = "R" if task.recurring_source_id else "N"
        new_prefix = f"{mode_prefix}{old_prefix}"
        sequence_key = (mode_prefix, old_prefix)
        sequences[sequence_key] = sequences.get(sequence_key, 0) + 1
        task.sub_task_id = f"{new_prefix}-{sequences[sequence_key]}"
        task.save(update_fields=["sub_task_id"], using=schema_editor.connection.alias)


class Migration(migrations.Migration):
    dependencies = [
        ("tasks", "0039_taskproject_created_by_employee"),
    ]

    operations = [
        migrations.RunPython(add_mode_prefix, migrations.RunPython.noop),
    ]
