from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0008_employee_belong_to_admin"),
        ("tasks", "0037_taskproject"),
    ]

    operations = [
        migrations.AddField(
            model_name="taskproject",
            name="created_by_admin",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="task_projects_created",
                to="accounts.admin",
            ),
        ),
    ]
