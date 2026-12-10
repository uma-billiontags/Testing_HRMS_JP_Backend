import tempfile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import Admin, AuthToken, Department, Employee
from tasks.models import Notification, Task, TaskRequest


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
