from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.channels.models import Channel, ChannelType
from apps.discussions.models import Reply, Thread
from apps.servers.models import (
    Membership,
    MembershipRole,
    MembershipStatus,
    MembershipSubject,
    Server,
)


User = get_user_model()


class DiscussionEditWorkflowTests(TestCase):
    def setUp(self):
        self.author = self._user("edit-author@example.com", "Edit Author")
        self.member = self._user("edit-member@example.com", "Edit Member")
        self.server = Server.objects.create(
            name="Edit Server",
            slug="edit-server",
            created_by=self.author,
        )
        for user in (self.author, self.member):
            membership = Membership.objects.create(
                user=user,
                server=self.server,
                role=MembershipRole.STUDENT,
                status=MembershipStatus.ACTIVE,
            )
            MembershipSubject.objects.create(
                membership=membership,
                subject_code="edit",
            )
        self.channel = Channel.objects.create(
            server=self.server,
            name="Edit Subject",
            slug="edit",
            subject_code="edit",
            channel_type=ChannelType.SUBJECT,
        )
        self.thread = Thread.objects.create(
            channel=self.channel,
            author=self.author,
            title="Original title",
            body="Original thread",
        )
        self.reply = Reply.objects.create(
            thread=self.thread,
            author=self.author,
            body="Original reply",
        )
        self.client.force_login(self.author)

    def _user(self, email, full_name):
        user = User.objects.create_user(
            email=email,
            password="TestPassword123!",
            full_name=full_name,
        )
        user.is_email_verified = True
        user.save(update_fields=["is_email_verified"])
        return user

    def test_author_can_edit_thread_and_reply_and_edited_labels_render(self):
        thread_form = self.client.get(
            reverse("discussions:edit_thread", args=[self.thread.pk])
        ).context["form"]
        reply_form = self.client.get(
            reverse("discussions:edit_reply", args=[self.reply.pk])
        ).context["form"]
        thread_response = self.client.post(
            reverse("discussions:edit_thread", args=[self.thread.pk]),
            {
                "revision": thread_form["revision"].value().isoformat(),
                "title": "Updated title",
                "body": "Updated thread",
            },
        )
        reply_response = self.client.post(
            reverse("discussions:edit_reply", args=[self.reply.pk]),
            {
                "revision": reply_form["revision"].value().isoformat(),
                "body": "Updated reply",
            },
        )

        self.assertEqual(thread_response.status_code, 302)
        self.assertEqual(reply_response.status_code, 302)
        self.thread.refresh_from_db()
        self.reply.refresh_from_db()
        self.assertEqual(self.thread.title, "Updated title")
        self.assertEqual(self.thread.body, "Updated thread")
        self.assertEqual(self.reply.body, "Updated reply")
        self.assertTrue(self.thread.is_edited)
        self.assertTrue(self.reply.is_edited)
        detail = self.client.get(
            reverse("discussions:thread_detail", args=[self.thread.pk])
        )
        self.assertContains(detail, "(Edited)")

    def test_non_author_receives_forbidden_for_thread_and_reply_edits(self):
        self.client.force_login(self.member)

        thread_response = self.client.post(
            reverse("discussions:edit_thread", args=[self.thread.pk]),
            {"title": "Unauthorized", "body": "Unauthorized"},
        )
        reply_response = self.client.post(
            reverse("discussions:edit_reply", args=[self.reply.pk]),
            {"body": "Unauthorized"},
        )

        self.assertEqual(thread_response.status_code, 403)
        self.assertEqual(reply_response.status_code, 403)
        self.thread.refresh_from_db()
        self.reply.refresh_from_db()
        self.assertEqual(self.thread.title, "Original title")
        self.assertEqual(self.thread.body, "Original thread")
        self.assertEqual(self.reply.body, "Original reply")
        self.assertFalse(self.thread.is_edited)
        self.assertFalse(self.reply.is_edited)

    def test_edit_forms_reject_blank_content(self):
        thread_response = self.client.post(
            reverse("discussions:edit_thread", args=[self.thread.pk]),
            {"title": "  ", "body": "Updated"},
        )
        reply_response = self.client.post(
            reverse("discussions:edit_reply", args=[self.reply.pk]),
            {"body": "  "},
        )

        self.assertEqual(thread_response.status_code, 200)
        self.assertEqual(reply_response.status_code, 200)
        self.thread.refresh_from_db()
        self.reply.refresh_from_db()
        self.assertEqual(self.thread.title, "Original title")
        self.assertEqual(self.reply.body, "Original reply")

    def test_stale_thread_and_reply_forms_cannot_overwrite_newer_edits(self):
        thread_revision = self.client.get(
            reverse("discussions:edit_thread", args=[self.thread.pk])
        ).context["form"]["revision"].value().isoformat()
        reply_revision = self.client.get(
            reverse("discussions:edit_reply", args=[self.reply.pk])
        ).context["form"]["revision"].value().isoformat()

        self.thread.body = "Newer thread edit"
        self.thread.save(update_fields=["body", "updated_at"])
        self.reply.body = "Newer reply edit"
        self.reply.save(update_fields=["body", "updated_at"])

        thread_response = self.client.post(
            reverse("discussions:edit_thread", args=[self.thread.pk]),
            {
                "revision": thread_revision,
                "title": "Stale title",
                "body": "Stale thread edit",
            },
        )
        reply_response = self.client.post(
            reverse("discussions:edit_reply", args=[self.reply.pk]),
            {
                "revision": reply_revision,
                "body": "Stale reply edit",
            },
        )

        self.assertEqual(thread_response.status_code, 409)
        self.assertEqual(reply_response.status_code, 409)
        self.assertContains(
            thread_response,
            "changed after the form was opened",
            status_code=409,
        )
        self.assertContains(
            reply_response,
            "changed after the form was opened",
            status_code=409,
        )
        self.thread.refresh_from_db()
        self.reply.refresh_from_db()
        self.assertEqual(self.thread.body, "Newer thread edit")
        self.assertEqual(self.reply.body, "Newer reply edit")

    def test_access_revoked_before_locked_save_denies_edit(self):
        edit_url = reverse("discussions:edit_thread", args=[self.thread.pk])
        revision = self.client.get(edit_url).context["form"]["revision"].value()

        with mock.patch(
            "apps.discussions.views.user_can_access_channel",
            side_effect=(True, False),
        ):
            response = self.client.post(
                edit_url,
                {
                    "revision": revision.isoformat(),
                    "title": "Denied title",
                    "body": "Denied body",
                },
            )

        self.assertEqual(response.status_code, 404)
        self.thread.refresh_from_db()
        self.assertEqual(self.thread.body, "Original thread")

    def test_inaccessible_and_missing_post_ids_both_return_not_found(self):
        no_subject_user = self._user(
            "no-subject@example.com",
            "No Subject",
        )
        Membership.objects.create(
            user=no_subject_user,
            server=self.server,
            role=MembershipRole.STUDENT,
            status=MembershipStatus.ACTIVE,
        )
        self.client.force_login(no_subject_user)

        existing_response = self.client.get(
            reverse("discussions:edit_thread", args=[self.thread.pk])
        )
        missing_response = self.client.get(
            reverse("discussions:edit_thread", args=[self.thread.pk + 1000])
        )

        self.assertEqual(existing_response.status_code, 404)
        self.assertEqual(missing_response.status_code, 404)
