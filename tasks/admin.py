# tasks/admin.py

from django.contrib import admin
from .models import Task


@admin.register(Task)
class TaskAdmin(admin.ModelAdmin):
    list_display = (
        "task_id", "task_name", "assigned_to",
        "priority", "task_status", "total_time_taken", "due_date",
    )
    list_filter = ("task_status", "priority")
    search_fields = ("task_id", "task_name", "assigned_to__name")
    readonly_fields = ("task_id", "assigned_date", "total_time_taken", "last_activity")
    
from .models import Task, TaskRequest

@admin.register(TaskRequest)
class TaskRequestAdmin(admin.ModelAdmin):
    list_display = ("id", "task", "created_by_name", "recipient_department", "recipient_name", "created_at")
    list_filter = ("recipient_department", "created_at")
    search_fields = ("task__task_id", "task__task_name", "content")
