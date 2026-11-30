from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0008_employee_belong_to_admin"),
        ("tasks", "0038_taskproject_created_by_admin"),
    ]

    operations = [
        migrations.AddField(
            model_name="taskproject",
            name="created_by_employee",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="task_projects_created_as_employee",
                to="accounts.employee",
            ),
        ),
    ]
