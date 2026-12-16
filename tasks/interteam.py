"""State transitions for ordered Inter-Team Task workflows."""

from django.db import transaction
from .models import InterTeamWorkflow, Task


READY_STATES = {Task.Status.SUBMITTED, Task.Status.RESUBMITTED, Task.Status.COMPLETED}


@transaction.atomic
def step_submitted(task):
    workflow = InterTeamWorkflow.objects.select_for_update().get(pk=task.inter_team_workflow_id)
    steps = list(workflow.steps.select_for_update().order_by("inter_team_sequence"))
    if workflow.status == InterTeamWorkflow.Status.COMPLETED:
        return workflow

    next_step = next(
        (step for step in steps if step.inter_team_sequence > task.inter_team_sequence and step.task_status not in READY_STATES),
        None,
    )
    for step in steps:
        step.inter_team_is_active = bool(
            next_step
            and step.pk == next_step.pk
            and next_step.department_request_status != Task.DepartmentRequestStatus.PENDING
        )
        step.save(update_fields=["inter_team_is_active"])

    if next_step:
        workflow.current_step = next_step.inter_team_sequence
        if next_step.department_request_status == Task.DepartmentRequestStatus.PENDING:
            workflow.status = InterTeamWorkflow.Status.WAITING_APPROVAL
        else:
            next_step.inter_team_is_active = True
            next_step.save(update_fields=["inter_team_is_active"])
            workflow.status = InterTeamWorkflow.Status.IN_PROGRESS
    elif all(step.task_status in READY_STATES for step in steps):
        workflow.current_step = workflow.total_steps
        workflow.status = InterTeamWorkflow.Status.SUBMITTED
    else:
        # A resubmitted step may have already-submitted steps both before and
        # after it. Find the first step that still needs work, preserving those proofs.
        pending = next((step for step in steps if step.task_status not in READY_STATES), None)
        if pending:
            pending.inter_team_is_active = True
            pending.save(update_fields=["inter_team_is_active"])
            workflow.current_step = pending.inter_team_sequence
            workflow.status = InterTeamWorkflow.Status.IN_PROGRESS
        else:
            workflow.status = InterTeamWorkflow.Status.SUBMITTED
    workflow.save(update_fields=["current_step", "status", "updated_at"])
    return workflow


@transaction.atomic
def department_request_approved(task):
    """Activate a requested series if it is the workflow's current step."""
    workflow = InterTeamWorkflow.objects.select_for_update().get(pk=task.inter_team_workflow_id)
    if (
        workflow.status == InterTeamWorkflow.Status.WAITING_APPROVAL
        and workflow.current_step == task.inter_team_sequence
        and task.department_request_status == Task.DepartmentRequestStatus.APPROVED
    ):
        workflow.steps.filter(inter_team_is_active=True).update(inter_team_is_active=False)
        workflow.steps.filter(pk=task.pk).update(inter_team_is_active=True)
        workflow.status = InterTeamWorkflow.Status.IN_PROGRESS
        workflow.save(update_fields=["status", "updated_at"])
        return True
    return False


@transaction.atomic
def department_request_rejected(task):
    workflow = InterTeamWorkflow.objects.select_for_update().get(pk=task.inter_team_workflow_id)
    workflow.steps.update(inter_team_is_active=False)
    workflow.status = InterTeamWorkflow.Status.REJECTED
    workflow.save(update_fields=["status", "updated_at"])


@transaction.atomic
def step_sent_to_rework(task):
    workflow = InterTeamWorkflow.objects.select_for_update().get(pk=task.inter_team_workflow_id)
    workflow.status = InterTeamWorkflow.Status.REWORK_NEEDED
    workflow.current_step = task.inter_team_sequence
    workflow.save(update_fields=["status", "current_step", "updated_at"])
    workflow.steps.exclude(pk=task.pk).update(inter_team_is_active=False)
    workflow.steps.filter(pk=task.pk).update(inter_team_is_active=True)
    return workflow


@transaction.atomic
def step_approved(task):
    workflow = InterTeamWorkflow.objects.select_for_update().get(pk=task.inter_team_workflow_id)
    steps = workflow.steps.all()
    if steps.exclude(task_status=Task.Status.COMPLETED).exists():
        workflow.status = InterTeamWorkflow.Status.SUBMITTED
    else:
        workflow.status = InterTeamWorkflow.Status.COMPLETED
        workflow.steps.update(inter_team_is_active=False)
    workflow.save(update_fields=["status", "updated_at"])
    return workflow
