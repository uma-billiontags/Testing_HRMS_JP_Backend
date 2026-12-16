import tempfile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Admin, AuthToken, Department, Employee
from attendance.models import Attendance
from tasks.models import InterTeamWorkflow, Notification, RecurringTaskDefinition, Task, TaskRequest


class TaskRequestAPITests(TestCase):
    def setUp(self):
        Department.objects.create(name="Engineering")
        Department.objects.create(name="Design")
        self.admin = Admin.objects.create(
            name="Admin User",
            email="admin@example.com",
            password="pass",
            is_active=True,
        )
        self.tl = Employee.objects.create(
            name="Lead Designer",
            email="tl.design@example.com",
            password="pass",
            department="Design",
            role="Team Lead",
            team_lead_slot=1,
            is_active=True,
        )
        self.sender = Employee.objects.create(
            name="Alice Dev",
            email="alice@example.com",
            password="pass",
            department="Engineering",
            role="Developer",
            is_active=True,
        )
        self.recipient = Employee.objects.create(
            name="Bob Designer",
            email="bob@example.com",
            password="pass",
            department="Design",
            role="Designer",
            is_active=True,
        )
        self.outsider = Employee.objects.create(
            name="Charlie Outsider",
            email="charlie@example.com",
            password="pass",
            department="Design",
            role="Designer",
            is_active=True,
        )

        self.sender_token = AuthToken.objects.create(employee=self.sender).key
        self.recipient_token = AuthToken.objects.create(employee=self.recipient).key
        self.outsider_token = AuthToken.objects.create(employee=self.outsider).key

        self.task = Task.objects.create(
            task_name="Build Task Request UI",
            department="Engineering",
            assigned_to=self.sender,
            assigned_by_admin=self.admin,
            created_by_admin=self.admin,
        )

        self.client = APIClient()

    def test_recipients_without_and_with_department_and_tl_label(self):
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {self.sender_token}")

        all_res = self.client.get("/api/tasks/request_recipients/")
        self.assertEqual(all_res.status_code, 200)
        by_name = {u["name"]: u for u in all_res.data}
        self.assertIn("Alice Dev", by_name)
        self.assertIn("Bob Designer", by_name)
        self.assertIn("Lead Designer", by_name)
        self.assertIn("Admin User", by_name)
        self.assertEqual(by_name["Lead Designer"]["display_role"], "TL-1")
        self.assertEqual(by_name["Admin User"]["display_role"], "Admin")

        dept_res = self.client.get("/api/tasks/request_recipients/?department=Design")
        self.assertEqual(dept_res.status_code, 200)
        dept_names = [u["name"] for u in dept_res.data]
        self.assertIn("Lead Designer", dept_names)
        self.assertIn("Bob Designer", dept_names)
        self.assertNotIn("Alice Dev", dept_names)
        self.assertNotIn("Admin User", dept_names)

    def test_multifile_send_receive_notification_workspace_flag_and_receiver_only_submit(self):
        with tempfile.TemporaryDirectory() as tmp_media:
            with override_settings(MEDIA_ROOT=tmp_media, USE_S3_STORAGE=False):
                self.client.credentials(HTTP_AUTHORIZATION=f"Token {self.sender_token}")
                file_1 = SimpleUploadedFile("spec.txt", b"hello request file", content_type="text/plain")
                file_2 = SimpleUploadedFile("mockup.png", b"png-bytes", content_type="image/png")

                # Send multiple files without specifying recipient_department
                post_res = self.client.post(
                    f"/api/tasks/{self.task.id}/requests/",
                    {
                        "recipient_key": f"employee:{self.recipient.id}",
                        "content": "Please share the updated Figma export.",
                        "attachments": [file_1, file_2],
                    },
                    format="multipart",
                )
                self.assertEqual(post_res.status_code, 201)
                req_id = post_res.data["id"]
                self.assertEqual(TaskRequest.objects.filter(task=self.task).count(), 1)
                self.assertEqual(post_res.data["recipient_department"], "Design")
                self.assertEqual(post_res.data["recipient_name"], "Bob Designer")
                self.assertEqual(len(post_res.data["attachments"]), 2)
                self.assertEqual([f["name"] for f in post_res.data["attachments"]], ["spec.txt", "mockup.png"])

                # Sender cannot submit requirement (receiver-only)
                sender_submit = self.client.post(
                    f"/api/tasks/{self.task.id}/requests/{req_id}/submit_requirement/",
                    {"response_content": "Spoofed response"},
                    format="multipart",
                )
                self.assertEqual(sender_submit.status_code, 403)

                # Recipient gets bell notification with is_task_in_user_workspace=False (stay on current page)
                self.client.credentials(HTTP_AUTHORIZATION=f"Token {self.recipient_token}")
                notif_res = self.client.get("/api/tasks/notifications/")
                self.assertEqual(notif_res.status_code, 200)
                self.assertEqual(len(notif_res.data), 1)
                notif = notif_res.data[0]
                self.assertEqual(notif["task_db_id"], self.task.id)
                self.assertFalse(notif["is_task_in_user_workspace"])
                self.assertIn("activity=request", notif["action_url"])
                self.assertIn("request_subtab=receive", notif["action_url"])

                # Recipient can fetch single task detail for in-place modal
                detail_res = self.client.get(f"/api/tasks/{self.task.id}/detail/")
                self.assertEqual(detail_res.status_code, 200)
                self.assertEqual(detail_res.data["id"], self.task.id)

                # Recipient downloads one of the request files via file_id endpoint
                req_file_id = post_res.data["attachments"][1]["id"]
                dl_req_file = self.client.get(
                    f"/api/tasks/{self.task.id}/requests/{req_id}/files/{req_file_id}/download/"
                )
                self.assertEqual(dl_req_file.status_code, 200)
                self.assertEqual(b"".join(dl_req_file.streaming_content), b"png-bytes")

                # Recipient submits requirement with multiple files
                resp_1 = SimpleUploadedFile("deliverable.pdf", b"pdf bytes", content_type="application/pdf")
                resp_2 = SimpleUploadedFile("preview.jpg", b"jpg bytes", content_type="image/jpeg")
                submit_res = self.client.post(
                    f"/api/tasks/{self.task.id}/requests/{req_id}/submit_requirement/",
                    {
                        "response_content": "Attached the exported PDF and preview.",
                        "response_attachments": [resp_1, resp_2],
                    },
                    format="multipart",
                )
                self.assertEqual(submit_res.status_code, 200)
                self.assertEqual(submit_res.data["response_content"], "Attached the exported PDF and preview.")
                self.assertEqual(len(submit_res.data["response_attachments"]), 2)
                self.assertIsNotNone(submit_res.data["responded_at"])

                # Sender notification has is_task_in_user_workspace=True (task belongs to sender)
                self.client.credentials(HTTP_AUTHORIZATION=f"Token {self.sender_token}")
                sender_notifs = self.client.get("/api/tasks/notifications/")
                self.assertEqual(sender_notifs.status_code, 200)
                self.assertEqual(len(sender_notifs.data), 1)
                self.assertTrue(sender_notifs.data[0]["is_task_in_user_workspace"])
                self.assertIn("request_subtab=send", sender_notifs.data[0]["action_url"])

                resp_file_id = submit_res.data["response_attachments"][0]["id"]
                dl_resp = self.client.get(
                    f"/api/tasks/{self.task.id}/requests/{req_id}/files/{resp_file_id}/download/"
                )
                self.assertEqual(dl_resp.status_code, 200)
                self.assertEqual(b"".join(dl_resp.streaming_content), b"pdf bytes")

                # Unrelated outsider is forbidden
                self.client.credentials(HTTP_AUTHORIZATION=f"Token {self.outsider_token}")
                self.assertEqual(self.client.get(f"/api/tasks/{self.task.id}/detail/").status_code, 403)
                self.assertEqual(self.client.get(f"/api/tasks/{self.task.id}/requests/").status_code, 403)
                self.assertTrue(Notification.objects.filter(recipient_employee=self.sender).exists())


class TeamLeadInterTeamRequestTests(TestCase):
    def setUp(self):
        Department.objects.create(name="Engineering")
        Department.objects.create(name="Design")
        self.admin = Admin.objects.create(name="System Admin", email="system.admin@example.com", password="pass", is_active=True)
        self.creator = Employee.objects.create(
            name="Engineering Lead", email="lead.eng@example.com", password="pass",
            department="Engineering", role="Team Lead", team_lead_slot=1, is_active=True,
        )
        self.destination_tl = Employee.objects.create(
            name="Design Lead", email="lead.design@example.com", password="pass",
            department="Design", role="Team Lead", team_lead_slot=1, is_active=True,
        )
        self.assignee = Employee.objects.create(
            name="Designer", email="designer@example.com", password="pass",
            department="Design", role="Designer", is_active=True,
        )
        self.creator_token = AuthToken.objects.create(employee=self.creator).key
        self.destination_token = AuthToken.objects.create(employee=self.destination_tl).key
        self.admin_token = AuthToken.objects.create(admin=self.admin).key
        Attendance.objects.create(
            employee=self.destination_tl, date=timezone.localdate(), in_time=timezone.localtime().time(),
            status=Attendance.Status.ON_TIME,
        )
        self.client = APIClient()

    def test_team_lead_can_create_from_personal_interteam_route_using_mine_scope(self):
        ranjith = Employee.objects.create(
            name="Ranjith", email="ranjith@example.com", password="pass",
            department="Engineering", role="Developer", belong_to_tl=self.creator, is_active=True,
        )
        uma = Employee.objects.create(
            name="Uma", email="uma@example.com", password="pass",
            department="Engineering", role="Developer", belong_to_tl=self.creator, is_active=True,
        )
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {self.creator_token}")
        created = self.client.post("/api/tasks/interteam/create/", {
            "project_name": "TL personal route workflow",
            "department": "Engineering",
            "workspace_scope": "mine",
            "series": [
                {"task_name": "Series 1", "assigned_to": ranjith.id, "allotted_hours": 2},
                {"task_name": "Series 2", "assigned_to": uma.id, "allotted_hours": 7},
            ],
        }, format="json")
        self.assertEqual(created.status_code, 201, created.data)
        workflow = InterTeamWorkflow.objects.get(pk=int(created.data["inter_team_task_id"].split("-")[-1]))
        first, second = list(workflow.steps.order_by("inter_team_sequence"))
        self.assertEqual(workflow.status, InterTeamWorkflow.Status.IN_PROGRESS)
        self.assertTrue(first.inter_team_is_active)
        self.assertFalse(second.inter_team_is_active)
        self.assertEqual(first.department_request_status, Task.DepartmentRequestStatus.NOT_REQUESTED)

        first.task_status = Task.Status.SUBMITTED
        first.save(update_fields=["task_status"])
        from tasks.interteam import step_submitted
        step_submitted(first)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {AuthToken.objects.create(employee=ranjith).key}")
        submitted = self.client.get("/api/tasks/project_tasks/?mode=interteam&scope=mine&bucket=submitted")
        self.assertEqual(submitted.status_code, 200, submitted.data)
        self.assertEqual([row["id"] for row in submitted.data], [first.id])

        first.task_status = Task.Status.COMPLETED
        second.task_status = Task.Status.COMPLETED
        Task.objects.bulk_update([first, second], ["task_status"])
        workflow.status = InterTeamWorkflow.Status.SUBMITTED
        workflow.save(update_fields=["status"])
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {self.creator_token}")
        creator_completed = self.client.get("/api/tasks/project_tasks/?mode=interteam&scope=team&bucket=completed")
        self.assertEqual(creator_completed.status_code, 200, creator_completed.data)
        self.assertEqual(creator_completed.data, [])

        workflow.status = InterTeamWorkflow.Status.COMPLETED
        workflow.save(update_fields=["status"])
        creator_completed = self.client.get("/api/tasks/project_tasks/?mode=interteam&scope=team&bucket=completed")
        self.assertEqual(creator_completed.status_code, 200, creator_completed.data)
        self.assertEqual({row["id"] for row in creator_completed.data}, {first.id, second.id})

    def test_cross_department_interteam_series_wait_for_destination_tl_and_handoff(self):
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {self.creator_token}")
        created = self.client.post("/api/tasks/interteam/create/", {
            "project_name": "Superbae",
            "department": "Design",
            "workspace_scope": "department_mine",
            "series": [
                {"task_name": "Design", "assigned_to": self.assignee.id, "allotted_hours": 2},
                {"task_name": "UI", "assigned_to": self.assignee.id, "allotted_hours": 3},
            ],
        }, format="json")
        self.assertEqual(created.status_code, 201, created.data)
        workflow = InterTeamWorkflow.objects.get(pk=int(created.data["inter_team_task_id"].split("-")[-1]))
        first, second = list(workflow.steps.order_by("inter_team_sequence"))
        self.assertEqual(workflow.status, InterTeamWorkflow.Status.WAITING_APPROVAL)
        self.assertFalse(first.inter_team_is_active)
        self.assertEqual(first.department_request_status, Task.DepartmentRequestStatus.PENDING)

        self.client.credentials(HTTP_AUTHORIZATION=f"Token {self.destination_token}")
        requests = self.client.get(
            "/api/tasks/project_tasks/?mode=interteam&scope=department_requests&department=Design&bucket=all&request_status=pending"
        )
        self.assertEqual(requests.status_code, 200, requests.data)
        self.assertEqual({row["id"] for row in requests.data}, {first.id, second.id})

        approved = self.client.post(f"/api/tasks/{first.id}/department-request-decision/", {"decision": "approve"}, format="json")
        self.assertEqual(approved.status_code, 200, approved.data)
        workflow.refresh_from_db()
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(workflow.status, InterTeamWorkflow.Status.IN_PROGRESS)
        self.assertTrue(first.inter_team_is_active)
        self.assertFalse(second.inter_team_is_active)

        from tasks.interteam import step_submitted
        first.task_status = Task.Status.SUBMITTED
        first.save(update_fields=["task_status"])
        step_submitted(first)
        second.refresh_from_db()
        workflow.refresh_from_db()
        self.assertFalse(second.inter_team_is_active)
        self.assertEqual(workflow.status, InterTeamWorkflow.Status.WAITING_APPROVAL)
        approved_second = self.client.post(f"/api/tasks/{second.id}/department-request-decision/", {"decision": "approve"}, format="json")
        self.assertEqual(approved_second.status_code, 200, approved_second.data)
        second.refresh_from_db()
        workflow.refresh_from_db()
        self.assertTrue(second.inter_team_is_active)
        self.assertEqual(workflow.current_step, 2)

    def test_admin_sees_all_interteam_requests_and_can_only_reassign_or_decide(self):
        alternate = Employee.objects.create(
            name="Second Designer", email="designer2@example.com", password="pass",
            department="Design", role="Designer", is_active=True,
        )
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {self.creator_token}")
        created = self.client.post("/api/tasks/interteam/create/", {
            "project_name": "Admin request visibility",
            "department": "Design",
            "workspace_scope": "department_mine",
            "series": [
                {"task_name": "Cross-team step", "assigned_to": self.assignee.id, "allotted_hours": 2},
            ],
        }, format="json")
        self.assertEqual(created.status_code, 201, created.data)
        task_id = created.data["steps"][0]["id"]

        self.client.credentials(HTTP_AUTHORIZATION=f"Token {self.admin_token}")
        requests = self.client.get("/api/tasks/project_tasks/?mode=interteam&scope=department_requests&bucket=all&request_status=pending")
        self.assertEqual(requests.status_code, 200, requests.data)
        self.assertEqual([row["id"] for row in requests.data], [task_id])

        reassigned = self.client.patch(f"/api/tasks/{task_id}/edit/", {"assigned_to": alternate.id}, format="json")
        self.assertEqual(reassigned.status_code, 200, reassigned.data)
        forbidden_edit = self.client.patch(f"/api/tasks/{task_id}/edit/", {"task_name": "Changed by admin"}, format="json")
        self.assertEqual(forbidden_edit.status_code, 403)
        decided = self.client.post(f"/api/tasks/{task_id}/department-request-decision/", {"decision": "approve"}, format="json")
        self.assertEqual(decided.status_code, 200, decided.data)

    def test_admin_request_queue_includes_regular_cross_department_tasks(self):
        task = Task.objects.create(
            task_name="Regular cross-department request",
            department="Design",
            assigned_to=self.assignee,
            created_by_employee=self.creator,
            assigned_by_employee=self.creator,
            department_request_status=Task.DepartmentRequestStatus.PENDING,
        )
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {self.admin_token}")
        requests = self.client.get("/api/tasks/project_tasks/?scope=department_requests&bucket=all&request_status=pending")
        self.assertEqual(requests.status_code, 200, requests.data)
        self.assertEqual([row["id"] for row in requests.data], [task.id])
        decided = self.client.post(f"/api/tasks/{task.id}/department-request-decision/", {"decision": "approve"}, format="json")
        self.assertEqual(decided.status_code, 200, decided.data)

    def test_recurring_schedule_is_visible_to_assignee_but_only_creator_can_change_dates(self):
        definition = RecurringTaskDefinition.objects.create(
            project_name="Design Project",
            department="Design",
            task_name="Daily Design Review",
            assigned_to=self.assignee,
            priority=Task.Priority.MEDIUM,
            allotted_time=1,
            start_date=timezone.localdate(),
            weekdays=[0, 1, 2, 3, 4, 5, 6],
            created_by_employee=self.creator,
        )
        assignee_token = AuthToken.objects.create(employee=self.assignee).key
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {assignee_token}")
        visible = self.client.get("/api/tasks/recurring/?scope=mine")
        self.assertEqual(visible.status_code, 200, visible.data)
        self.assertEqual([row["id"] for row in visible.data], [definition.id])
        self.assertFalse(visible.data[0]["can_manage"])
        denied = self.client.post(
            f"/api/tasks/recurring/{definition.id}/toggle_date/",
            {"date": timezone.localdate().isoformat()}, format="json",
        )
        self.assertEqual(denied.status_code, 403)

        self.client.credentials(HTTP_AUTHORIZATION=f"Token {self.creator_token}")
        creator_view = self.client.get("/api/tasks/recurring/?scope=team")
        self.assertTrue(creator_view.data[0]["can_manage"])
        toggled = self.client.post(
            f"/api/tasks/recurring/{definition.id}/toggle_date/",
            {"date": timezone.localdate().isoformat()}, format="json",
        )
        self.assertEqual(toggled.status_code, 200, toggled.data)
        self.assertTrue(toggled.data["definition"]["can_manage"])
