from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("tasks", "0036_remove_urgent_and_under_review")]

    operations = [
        migrations.CreateModel(
            name="TaskProject",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("project_name", models.CharField(max_length=255)),
                ("department", models.CharField(max_length=100)),
                ("mode", models.CharField(choices=[("normal", "Normal"), ("recurring", "Recurring")], default="normal", max_length=10)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={"ordering": ["project_name"]},
        ),
        migrations.AddConstraint(
            model_name="taskproject",
            constraint=models.UniqueConstraint(fields=("project_name", "department", "mode"), name="unique_task_project_department_mode"),
        ),
    ]
