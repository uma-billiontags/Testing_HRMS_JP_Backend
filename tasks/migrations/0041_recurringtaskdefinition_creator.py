from django.db import migrations, models
import django.db.models.deletion


def copy_reporter_to_creator(apps, schema_editor):
    Definition = apps.get_model("tasks", "RecurringTaskDefinition")
    database = schema_editor.connection.alias
    for definition in Definition.objects.using(database).all().iterator():
        definition.created_by_admin_id = definition.assigned_by_admin_id
        definition.created_by_employee_id = definition.assigned_by_employee_id
        definition.save(update_fields=["created_by_admin", "created_by_employee"], using=database)


class Migration(migrations.Migration):
    dependencies = [
        ("tasks", "0040_mode_prefix_sub_task_ids"),
    ]

    operations = [
        migrations.AddField(
            model_name="recurringtaskdefinition",
            name="created_by_admin",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="recurring_definitions_created", to="accounts.admin"),
        ),
        migrations.AddField(
            model_name="recurringtaskdefinition",
            name="created_by_employee",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="recurring_definitions_created_as_employee", to="accounts.employee"),
        ),
        migrations.RunPython(copy_reporter_to_creator, migrations.RunPython.noop),
    ]
