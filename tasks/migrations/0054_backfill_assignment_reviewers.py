from django.db import migrations


def backfill_assignment_reviewers(apps, schema_editor):
    Assignment = apps.get_model("tasks", "TaskAssignment")
    ActivityLog = apps.get_model("tasks", "ActivityLog")
    database = schema_editor.connection.alias

    for assignment in Assignment.objects.using(database).filter(status="completed").iterator():
        task = assignment.task
        admin_id = task.reviewed_by_admin_id
        employee_id = task.reviewed_by_employee_id
        if not admin_id and not employee_id:
            approval = ActivityLog.objects.using(database).filter(
                task_id=assignment.task_id,
                action="approved",
            ).order_by("-created_at").first()
            if approval:
                admin_id = approval.actor_admin_id
                employee_id = approval.actor_employee_id
        if admin_id or employee_id:
            Assignment.objects.using(database).filter(pk=assignment.pk).update(
                reviewed_by_admin_id=admin_id,
                reviewed_by_employee_id=employee_id,
            )


class Migration(migrations.Migration):
    dependencies = [
        ("tasks", "0053_taskassignment_reviewed_by_admin_and_more"),
    ]

    operations = [
        migrations.RunPython(backfill_assignment_reviewers, migrations.RunPython.noop),
    ]
