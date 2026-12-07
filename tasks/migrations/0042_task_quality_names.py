from django.db import migrations, models


QUALITY_VALUE_RENAMES = {
    "needs_improvement": "satisfactory",
    "rework_needed": "below_expectations",
    "rejected": "unsatisfactory",
}


def rename_quality_values(apps, schema_editor):
    Task = apps.get_model("tasks", "Task")
    database = schema_editor.connection.alias
    for old_value, new_value in QUALITY_VALUE_RENAMES.items():
        Task.objects.using(database).filter(quality_of_task=old_value).update(quality_of_task=new_value)


def restore_quality_values(apps, schema_editor):
    Task = apps.get_model("tasks", "Task")
    database = schema_editor.connection.alias
    for old_value, new_value in QUALITY_VALUE_RENAMES.items():
        Task.objects.using(database).filter(quality_of_task=new_value).update(quality_of_task=old_value)


class Migration(migrations.Migration):
    dependencies = [
        ("tasks", "0041_recurringtaskdefinition_creator"),
    ]

    operations = [
        migrations.RunPython(rename_quality_values, restore_quality_values),
        migrations.AlterField(
            model_name="task",
            name="quality_of_task",
            field=models.CharField(
                blank=True,
                choices=[
                    ("excellent", "Excellent"),
                    ("good", "Good"),
                    ("satisfactory", "Satisfactory"),
                    ("below_expectations", "Below Expectations"),
                    ("unsatisfactory", "Unsatisfactory"),
                ],
                max_length=25,
            ),
        ),
    ]
