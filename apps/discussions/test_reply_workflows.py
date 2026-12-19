from unittest import mock
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.channels.models import Channel, ChannelType
from apps.discussions.anonymity.models import ThreadAlias
from apps.discussions.anonymity.service import AliasAllocationError
from apps.discussions.models import Reply, Thread
from apps.notifications.models import Notification
from apps.notifications.services import notify_reply_created
from apps.servers.models import (
    Membership,
    MembershipRole,
    MembershipStatus,
    MembershipSubject,
    Server,
)


User = get_user_model()


class ThreadReplyWorkflowTests(TestCase):
    def setUp(self):
        self.author = self._user("detail-author@example.com", "Detail Author")
        self.member = self._user("detail-member@example.com", "Detail Member")
        self.outsider = self._user("detail-outsider@example.com", "Detail Outsider")
        self.server = Server.objects.create(
            name="Detail Server",
            slug="detail-server",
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
                subject_code="detail",
            )
        self.channel = Channel.objects.create(
            server=self.server,
            name="Detail Subject",
            slug="detail",
            subject_code="detail",
            channel_type=ChannelType.SUBJECT,
        )
        self.thread = Thread.objects.create(
            channel=self.channel,
            author=self.author,
            title="Thread detail",
            body="Thread body",
        )
        self.url = reverse("discussions:thread_detail", args=[self.thread.pk])
        self.client.force_login(self.member)

    def _user(self, email, full_name):
        user = User.objects.create_user(
            email=email,
            password="TestPassword123!",
            full_name=full_name,
        )
        user.is_email_verified = True
        user.save(update_fields=["is_email_verified"])
        return user

    def test_member_can_submit_reply_and_count_updates(self):
        response = self.client.post(self.url, self.reply_data("A helpful answer"))

        self.assertRedirects(response, self.url)
        reply = Reply.objects.get(thread=self.thread)
        self.assertEqual(reply.author, self.member)
        notification = Notification.objects.get(reply=reply)
        self.assertEqual(notification.user, self.author)
        self.assertFalse(notification.is_read)
        self.assertEqual(notification.target_url, self.url)
        page = self.client.get(self.url)
        self.assertEqual(page.context["reply_count"], 1)
        self.assertContains(page, "Show replies (1)")
        self.assertContains(page, "A helpful answer")

    def test_anonymous_reply_uses_thread_alias_display(self):
        response = self.client.post(
            self.url,
            self.reply_data("An anonymous answer", anonymous=True),
        )

        self.assertRedirects(response, self.url)
        reply = Reply.objects.get(thread=self.thread)
        alias = ThreadAlias.objects.get(thread=self.thread, user=self.member)

        page = self.client.get(self.url)

        self.assertContains(page, alias.label)
        self.assertNotContains(page, "Detail Member")
        self.assertNotContains(page, self.member.email)
        self.assertTrue(reply.is_anonymous)

    def test_reply_submission_key_prevents_duplicate_retries(self):
        data = self.reply_data("Submitted once")

        first_response = self.client.post(self.url, data)
        retry_response = self.client.post(self.url, data)

        self.assertRedirects(first_response, self.url)
        self.assertRedirects(retry_response, self.url)
        self.assertEqual(Reply.objects.filter(thread=self.thread).count(), 1)
        self.assertEqual(
            Notification.objects.filter(reply__thread=self.thread).count(),
            1,
        )

    def test_reply_notifies_thread_owner_and_prior_reply_authors_only(self):
        first_response = self.client.post(
            self.url,
            self.reply_data("First participant reply"),
        )
        self.assertRedirects(first_response, self.url)
        first_reply = Reply.objects.get(body="First participant reply")
        first_notification = Notification.objects.get(reply=first_reply)
        self.assertEqual(first_notification.user, self.author)

        self.client.force_login(self.author)
        second_response = self.client.post(
            self.url,
            self.reply_data("Thread author's reply"),
        )

        self.assertRedirects(second_response, self.url)
        second_reply = Reply.objects.get(body="Thread author's reply")
        second_notifications = Notification.objects.filter(reply=second_reply)
        self.assertEqual(
            set(second_notifications.values_list("user_id", flat=True)),
            {self.member.pk},
        )
        notification = second_notifications.get()
        self.assertEqual(notification.reply_id, second_reply.pk)
        self.assertEqual(notification.target_url, self.url)
        self.assertFalse(notification.is_read)
        self.assertNotIn(self.author.full_name, notification.message)
        self.assertNotIn(self.author.email, notification.message)

    def test_reply_form_renders_a_hidden_submission_key(self):
        response = self.client.get(self.url)

        self.assertContains(response, 'name="submission_key"')
        self.assertContains(response, 'type="hidden"')

    def test_access_validation_failure_during_publish_returns_not_found(self):
        # Revoke the member's access by deactivating their membership
        membership = Membership.objects.get(user=self.member, server=self.server)
        membership.status = MembershipStatus.LEFT
        membership.save(update_fields=["status"])

        response = self.client.post(
            self.url,
            self.reply_data("Access revoked"),
        )

        self.assertEqual(response.status_code, 404)
        self.assertFalse(Reply.objects.filter(body="Access revoked").exists())
        self.assertEqual(Notification.objects.count(), 0)

    def test_invalid_reply_does_not_create_notification(self):
        response = self.client.post(self.url, self.reply_data(""))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(Reply.objects.filter(thread=self.thread).exists())
        self.assertEqual(Notification.objects.count(), 0)

    def test_notification_failure_rolls_back_reply_and_notification(self):
        original_dispatch = notify_reply_created

        def dispatch_then_fail(reply):
            created = original_dispatch(reply)
            self.assertTrue(created)
            raise RuntimeError("simulated notification failure")

        with mock.patch(
            "apps.discussions.anonymity.posting.notify_reply_created",
            side_effect=dispatch_then_fail,
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "simulated notification failure",
            ):
                self.client.post(
                    self.url,
                    self.reply_data("Reply that must roll back"),
                )

        self.assertFalse(
            Reply.objects.filter(
                thread=self.thread,
                body="Reply that must roll back",
            ).exists()
        )
        self.assertEqual(Notification.objects.count(), 0)

    def test_alias_capacity_error_is_recoverable_and_does_not_save_reply(self):
        with mock.patch(
            "apps.discussions.anonymity.posting.ensure_alias_for_post",
            side_effect=AliasAllocationError("no labels"),
        ):
            response = self.client.post(
                self.url,
                self.reply_data("Anonymous attempt", anonymous=True),
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Anonymous aliases are unavailable")
        self.assertFalse(Reply.objects.filter(body="Anonymous attempt").exists())

    def test_replies_are_single_level_chronological_and_hidden_by_default(self):
        Reply.objects.create(
            thread=self.thread,
            author=self.member,
            body="First chronological reply",
        )
        Reply.objects.create(
            thread=self.thread,
            author=self.author,
            body="Second chronological reply",
        )

        response = self.client.get(self.url)

        self.assertContains(response, 'aria-expanded="false"')
        self.assertContains(response, 'id="reply-list" class="reply-list" hidden')
        self.assertLess(
            response.content.index(b"First chronological reply"),
            response.content.index(b"Second chronological reply"),
        )
        self.assertEqual(len(response.context["reply_items"]), 2)

    def test_large_reply_history_is_paginated_without_exposing_models(self):
        Reply.objects.bulk_create(
            [
                Reply(
                    thread=self.thread,
                    author=self.member,
                    body="Paginated reply {}".format(index),
                )
                for index in range(21)
            ]
        )

        first_page = self.client.get(self.url)
        second_page = self.client.get(self.url, {"replies_page": 2})

        self.assertEqual(len(first_page.context["reply_items"]), 20)
        self.assertEqual(len(second_page.context["reply_items"]), 1)
        self.assertEqual(second_page.context["reply_count"], 21)
        self.assertNotIn("page_obj", second_page.context)
        self.assertTrue(
            all(
                isinstance(item, dict)
                for item in second_page.context["reply_items"]
            )
        )
        self.assertContains(second_page, "Page 2 of 2")
        self.assertContains(second_page, "replies_page=1")

    def test_nonmember_cannot_view_or_reply(self):
        self.client.force_login(self.outsider)

        get_response = self.client.get(self.url)
        post_response = self.client.post(self.url, {"body": "Unauthorized"})

        self.assertEqual(get_response.status_code, 404)
        self.assertEqual(post_response.status_code, 404)
        self.assertFalse(Reply.objects.filter(body="Unauthorized").exists())
        self.assertEqual(Notification.objects.count(), 0)

    def test_anonymous_reply_author_sees_the_same_pseudonym(self):
        self.client.post(
            self.url,
            self.reply_data("My anonymous answer", anonymous=True),
        )

        alias = ThreadAlias.objects.get(thread=self.thread, user=self.member)

        self.client.force_login(self.member)
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, alias.label)
        self.assertNotContains(response, self.member.full_name)
        self.assertNotContains(response, self.member.email)

    def test_anonymous_reply_does_not_expose_author_model_in_context(self):
        self.client.post(
            self.url,
            self.reply_data("Private identity", anonymous=True),
        )

        # Verify the persisted reply is actually anonymous.
        reply = Reply.objects.get(
            thread=self.thread,
            body="Private identity",
        )
        self.assertTrue(reply.is_anonymous)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)

        reply_items = response.context["reply_items"]

        self.assertEqual(len(reply_items), 1)
        self.assertIsInstance(reply_items[0], dict)

        # Check the top-level reply context.
        for forbidden_key in ("author", "user", "email", "author_id"):
            self.assertNotIn(forbidden_key, reply_items[0])

                # Ensure the nested identity exposes only approved public fields.
        identity = reply_items[0]["identity"]

        self.assertEqual(
            set(vars(identity)),
            {"display_name", "is_anonymous", "show_author_badge"},
        )

    def test_anonymous_reply_alias_is_stable_after_page_reload(self):
        self.client.post(
            self.url,
            self.reply_data("Stable anonymous identity", anonymous=True),
        )

        alias = ThreadAlias.objects.get(thread=self.thread, user=self.member)

        first_response = self.client.get(self.url)
        second_response = self.client.get(self.url)

        self.assertContains(first_response, alias.label)
        self.assertContains(second_response, alias.label)
        self.assertEqual(
            ThreadAlias.objects.filter(thread=self.thread, user=self.member).count(),
            1,
        )

    def reply_data(self, body, anonymous=False):
        data = {
            "body": body,
            "submission_key": str(uuid4()),
        }
        if anonymous:
            data["is_anonymous"] = "on"
        return data
