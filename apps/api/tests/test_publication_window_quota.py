"""Agent API quota reserves the intended publication window, not creation day."""

from __future__ import annotations

import json
from datetime import timedelta

from django.test import Client, TestCase
from django.utils import timezone

from apps.accounts.models import User
from apps.api_keys import services
from apps.composer.models import PlatformPost, Post
from apps.media_library.models import MediaAsset
from apps.members.models import PERMISSION_KEYS, OrgMembership, WorkspaceMembership
from apps.organizations.models import Organization
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace


class TestPublicationWindowQuota(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            email="quota-owner@example.com",
            password="testpass123",
            name="Quota Owner",
            tos_accepted_at=timezone.now(),
        )
        cls.org = Organization.objects.create(name="Quota Org")
        cls.workspace = Workspace.objects.create(name="Quota Workspace", organization=cls.org)
        OrgMembership.objects.create(user=cls.user, organization=cls.org, org_role=OrgMembership.OrgRole.OWNER)
        WorkspaceMembership.objects.create(
            user=cls.user, workspace=cls.workspace, workspace_role=WorkspaceMembership.WorkspaceRole.OWNER
        )
        cls.account = SocialAccount.objects.create(
            workspace=cls.workspace,
            platform="instagram_login",
            account_platform_id="ig-quota-test",
            account_name="Quota Test",
            connection_status="connected",
        )
        cls.image = MediaAsset.objects.create(
            organization=cls.org,
            workspace=cls.workspace,
            file="test/quota.jpg",
            filename="quota.jpg",
            media_type=MediaAsset.MediaType.IMAGE,
            mime_type="image/jpeg",
        )

    def setUp(self):
        issued = services.issue_api_key(
            workspace=self.workspace,
            social_accounts=[self.account],
            issued_by=self.user,
            name="quota key",
            permissions=list(PERMISSION_KEYS),
        )
        self.client = Client(HTTP_AUTHORIZATION=f"Bearer {issued.plaintext_token}")
        self.now = timezone.now().replace(microsecond=0)
        self.start = self.now + timedelta(days=3)

    def _limit(self, limit):
        self.account.daily_post_limit_override = limit
        self.account.save(update_fields=["daily_post_limit_override"])

    def _seed(self, when, *, status="scheduled", old_update=False, parent_time=False):
        post = Post.objects.create(
            workspace=self.workspace, caption="existing", scheduled_at=when if parent_time else None
        )
        child = PlatformPost.objects.create(
            post=post,
            social_account=self.account,
            status=status,
            scheduled_at=when if status == "scheduled" and not parent_time else None,
            published_at=when if status == "published" else None,
        )
        if old_update:
            PlatformPost.objects.filter(pk=child.pk).update(updated_at=self.now - timedelta(days=3))
        return post

    def _create(self, when=None):
        payload = {
            "social_account_id": str(self.account.id),
            "caption": "new calendar item",
            "media_asset_ids": [str(self.image.id)],
            "action": "schedule" if when else "draft",
        }
        if when:
            payload["scheduled_at"] = when.isoformat()
        return self.client.post(
            "/api/v1/posts/", data=json.dumps(payload), content_type="application/json", secure=True
        )

    def _schedule(self, post_id, when):
        return self.client.post(
            f"/api/v1/posts/{post_id}/schedule",
            data=json.dumps({"scheduled_at": when.isoformat()}),
            content_type="application/json",
            secure=True,
        )

    def _mcp(self, name, arguments):
        response = self.client.post(
            "/api/v1/mcp/",
            data=json.dumps(
                {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
            ),
            content_type="application/json",
            secure=True,
        )
        return response.json()

    def test_monthly_calendar_can_be_created_in_one_day(self):
        for i in range(25):
            self._seed(self.start + timedelta(days=i))
        response = self._create(self.start + timedelta(days=25))
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(PlatformPost.objects.filter(social_account=self.account, status="scheduled").count(), 26)

    def test_earlier_slot_checks_future_reservations_even_if_created_days_ago(self):
        self._limit(2)
        self._seed(self.start + timedelta(hours=2), old_update=True)
        self._seed(self.start + timedelta(hours=23), old_update=True, parent_time=True)
        response = self._create(self.start)
        self.assertEqual(response.status_code, 429, response.content)
        self.assertEqual(response.json()["tier"], "platform_quota:instagram_login")
        self.assertEqual(response.json()["limit"], 2)
        self.assertGreaterEqual(int(response.headers["Retry-After"]), 1)
        self.assertEqual(PlatformPost.objects.filter(social_account=self.account).count(), 2)

    def test_two_separate_24_hour_windows_are_not_combined(self):
        self._limit(2)
        self._seed(self.start - timedelta(hours=23))
        self._seed(self.start + timedelta(hours=23))
        response = self._create(self.start)
        self.assertEqual(response.status_code, 201, response.content)

    def test_edit_of_an_old_publication_does_not_consume_current_budget(self):
        self._limit(1)
        self._seed(self.now - timedelta(days=4), status="published")
        response = self._create(self.now + timedelta(hours=1))
        self.assertEqual(response.status_code, 201, response.content)

    def test_recent_publication_uses_actual_publication_time(self):
        self._limit(1)
        self._seed(self.now - timedelta(hours=2), status="published", old_update=True)
        response = self._create(self.now + timedelta(hours=1))
        self.assertEqual(response.status_code, 429, response.content)

    def test_rest_schedule_draft_uses_future_publication_window(self):
        self._limit(1)
        self._seed(self.start)
        draft = self._create()
        self.assertEqual(draft.status_code, 201, draft.content)
        response = self._schedule(draft.json()["id"], self.start + timedelta(days=2))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["id"], draft.json()["id"])
        self.assertEqual(response.json()["status"], "scheduled")

    def test_reschedule_checks_destination_and_does_not_count_itself(self):
        self._limit(1)
        self._seed(self.start)
        original = self.start + timedelta(days=2)
        moving = self._seed(original)
        url = f"/api/v1/posts/{moving.id}"
        blocked = self.client.patch(
            url, data=json.dumps({"scheduled_at": self.start.isoformat()}), content_type="application/json", secure=True
        )
        self.assertEqual(blocked.status_code, 429, blocked.content)
        self.assertEqual(moving.platform_posts.get().scheduled_at, original)
        moved = original + timedelta(hours=1)
        allowed = self.client.patch(
            url,
            data=json.dumps({"scheduled_at": moved.isoformat()}),
            content_type="application/json",
            secure=True,
        )
        self.assertEqual(allowed.status_code, 200, allowed.content)
        self.assertEqual(moving.platform_posts.get().scheduled_at, moved)

    def test_mcp_schedule_post_uses_future_publication_window(self):
        self._limit(1)
        self._seed(self.start)
        response = self._mcp(
            "schedule_post",
            {
                "social_account_id": str(self.account.id),
                "caption": "MCP calendar item",
                "media_asset_ids": [str(self.image.id)],
                "scheduled_at": (self.start + timedelta(days=2)).isoformat(),
            },
        )
        self.assertNotIn("error", response, response)
        self.assertEqual(json.loads(response["result"]["content"][0]["text"])["status"], "scheduled")

    def test_mcp_schedule_draft_uses_future_publication_window(self):
        self._limit(1)
        self._seed(self.start)
        draft = self._create()
        self.assertEqual(draft.status_code, 201, draft.content)
        response = self._mcp(
            "schedule_draft",
            {"post_id": draft.json()["id"], "scheduled_at": (self.start + timedelta(days=2)).isoformat()},
        )
        self.assertNotIn("error", response, response)
        self.assertEqual(json.loads(response["result"]["content"][0]["text"])["status"], "scheduled")

    def test_zero_override_still_locks_scheduling(self):
        self._limit(0)
        response = self._create(self.start)
        self.assertEqual(response.status_code, 429, response.content)
        self.assertEqual(response.json()["limit"], 0)
        self.assertFalse(PlatformPost.objects.filter(social_account=self.account).exists())
