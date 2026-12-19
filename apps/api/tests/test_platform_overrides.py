"""Gap 2: per-platform overrides of title/caption/first_comment on POST /posts.

The cookie-authenticated UI accepts three form fields per account
(see [apps/composer/views.py:85-96]) and writes them into
``PlatformPost.platform_specific_*``. The Agent API now exposes the same
mechanism via ``platform_overrides`` on ``CreatePostRequest``.

Tests cover:

* Each override field independently applies (only the ones provided).
* Sending ``null`` (or omitting) leaves the post's default in place.
* The override social_account_id must match the post's target account.
"""

from __future__ import annotations

import json

import pytest
from django.test import Client
from django.utils import timezone

from apps.api_keys import services
from apps.composer.models import PlatformPost, Post
from apps.members.models import PERMISSION_KEYS, OrgMembership, WorkspaceMembership


class _SecureClient(Client):
    def generic(self, method, path, *args, **kwargs):
        kwargs["secure"] = True
        return super().generic(method, path, *args, **kwargs)


@pytest.fixture
def user(db):
    from apps.accounts.models import User

    return User.objects.create_user(
        email="overrides@example.com",
        password="testpass123",
        name="Overrides",
        tos_accepted_at=timezone.now(),
    )


@pytest.fixture
def organization(db):
    from apps.organizations.models import Organization

    return Organization.objects.create(name="Overrides Org")


@pytest.fixture
def workspace(db, organization):
    from apps.workspaces.models import Workspace

    return Workspace.objects.create(name="Overrides WS", organization=organization)


@pytest.fixture
def owner_memberships(db, user, organization, workspace):
    OrgMembership.objects.create(user=user, organization=organization, org_role=OrgMembership.OrgRole.OWNER)
    return WorkspaceMembership.objects.create(
        user=user, workspace=workspace, workspace_role=WorkspaceMembership.WorkspaceRole.OWNER
    )


@pytest.fixture
def social_account(db, workspace):
    from apps.social_accounts.models import SocialAccount

    return SocialAccount.objects.create(
        workspace=workspace,
        platform="linkedin_personal",
        account_platform_id="li-overrides",
        account_name="Overrides LinkedIn",
        connection_status="connected",
    )


@pytest.fixture
def issued_key(db, user, owner_memberships, workspace, social_account):
    return services.issue_api_key(
        workspace=workspace,
        social_accounts=[social_account],
        issued_by=user,
        name="overrides",
        permissions=list(PERMISSION_KEYS),
    )


@pytest.fixture
def client_with_token(issued_key):
    return _SecureClient(HTTP_AUTHORIZATION=f"Bearer {issued_key.plaintext_token}")


def _post(client, body: dict):
    return client.post("/api/v1/posts/", data=json.dumps(body), content_type="application/json")


@pytest.mark.django_db
class TestPlatformOverrides:
    @pytest.mark.parametrize("post_type", ["story", "reel"])
    def test_instagram_format_round_trips_through_api(self, client_with_token, social_account, post_type):
        social_account.platform = "instagram_login"
        social_account.save(update_fields=["platform"])
        if post_type in {"story", "reel"}:
            from apps.media_library.models import MediaAsset

            asset = MediaAsset.objects.create(
                workspace=social_account.workspace,
                organization=social_account.workspace.organization,
                filename="story.png",
                media_type="video" if post_type == "reel" else "image",
                mime_type="video/mp4" if post_type == "reel" else "image/png",
                processing_status="completed",
            )
            media_ids = [str(asset.id)]
        else:
            media_ids = []
        response = _post(
            client_with_token,
            {
                "social_account_id": str(social_account.id),
                "caption": "Dia das Crianças",
                "post_type": post_type,
                "media_asset_ids": media_ids,
                "action": "draft",
            },
        )
        assert response.status_code == 201, response.content
        body = response.json()
        assert body["platform_posts"][0]["post_type"] == post_type
        assert body["media_asset_ids"] == media_ids
        readback = client_with_token.get(f"/api/v1/posts/{body['id']}")
        assert readback.json()["platform_posts"][0]["post_type"] == post_type
        assert readback.json()["media_asset_ids"] == media_ids

    def _story_body(self, social_account, **extra):
        from apps.media_library.models import MediaAsset

        social_account.platform = "instagram_login"
        social_account.save(update_fields=["platform"])
        asset = MediaAsset.objects.create(
            workspace=social_account.workspace,
            organization=social_account.workspace.organization,
            filename="story.png",
            media_type="image",
            mime_type="image/png",
            processing_status="completed",
        )
        return {
            "social_account_id": str(social_account.id),
            "caption": "Novo post",
            "post_type": "story",
            "media_asset_ids": [str(asset.id)],
            **extra,
        }

    def test_story_mentions_round_trip_and_can_be_replaced(self, client_with_token, social_account):
        body = self._story_body(
            social_account, mentions=[{"username": "@_brandone", "x": 0.5, "y": 0.8}, {"username": "brandtwo.dev"}]
        )
        response = _post(client_with_token, body)
        assert response.status_code == 201, response.content
        post_id = response.json()["id"]
        assert [m["username"] for m in response.json()["platform_posts"][0]["mentions"]] == [
            "_brandone",
            "brandtwo.dev",
        ]
        pp = Post.objects.get(id=post_id).platform_posts.get()
        # Exactly what the provider forwards to Instagram.
        assert pp.platform_extra == {
            "post_type": "story",
            "user_tags": [{"username": "_brandone", "x": 0.5, "y": 0.8}, {"username": "brandtwo.dev"}],
        }

        def patch(payload):
            return client_with_token.patch(
                f"/api/v1/posts/{post_id}", data=json.dumps(payload), content_type="application/json"
            )

        assert patch({"caption": "Outro"}).json()["platform_posts"][0]["mentions"][0]["username"] == "_brandone"
        replaced = patch({"mentions": [{"username": "3brand"}]}).json()["platform_posts"][0]
        assert [m["username"] for m in replaced["mentions"]] == ["3brand"]
        assert replaced["post_type"] == "story"
        assert patch({"mentions": []}).json()["platform_posts"][0]["mentions"] == []

    def test_a_story_without_mentions_reports_its_group(self, client_with_token, social_account, settings):
        social_account.account_handle = "brandtwo.dev"
        social_account.save(update_fields=["account_handle"])
        settings.INSTAGRAM_MENTION_GROUP = ("_brandone", "brandtwo.dev")
        body = self._story_body(social_account)

        def mentions(payload):
            return [m["username"] for m in _post(client_with_token, payload).json()["platform_posts"][0]["mentions"]]

        assert mentions(body) == ["_brandone"]
        assert mentions({**body, "mentions": []}) == []

    @pytest.mark.parametrize(
        "mentions",
        [
            [{"username": "nome com espaco"}],
            [{"username": "_brandone"}, {"username": "@_BRANDONE"}],
            [{"username": "_brandone", "x": 0.5}],
            [{"username": "_brandone", "x": 2, "y": 0.5}],
        ],
    )
    def test_a_bad_story_mention_creates_nothing(self, client_with_token, social_account, mentions):
        response = _post(client_with_token, self._story_body(social_account, mentions=mentions))
        assert response.status_code == 422
        assert not Post.objects.exists()

    def _patch(self, client, post_id, payload):
        return client.patch(f"/api/v1/posts/{post_id}", data=json.dumps(payload), content_type="application/json")

    def test_a_feed_post_takes_mentions_and_collaborators(self, client_with_token, social_account, settings):
        social_account.account_handle = "brandtwo.dev"
        social_account.save(update_fields=["account_handle"])
        settings.INSTAGRAM_MENTION_GROUP = ("_brandone", "brandtwo.dev")
        body = self._story_body(social_account)
        body.pop("post_type")
        created = _post(client_with_token, body).json()
        # The group is tagged by default; nobody is ever invited by default.
        assert [m["username"] for m in created["platform_posts"][0]["mentions"]] == ["_brandone"]
        assert created["platform_posts"][0]["collaborators"] == []

        def patched(payload):
            response = self._patch(client_with_token, created["id"], payload)
            assert response.status_code == 200, response.content
            return response.json()["platform_posts"][0]

        assert patched({"collaborators": ["@partnerbrand"]})["collaborators"] == ["partnerbrand"]
        kept = patched({"caption": "Outro"})
        assert kept["collaborators"] == ["partnerbrand"]
        assert [m["username"] for m in kept["mentions"]] == ["_brandone"]
        assert patched({"collaborators": []})["collaborators"] == []
        too_many = self._patch(client_with_token, created["id"], {"collaborators": ["a", "b", "c", "d"]})
        assert too_many.status_code == 422

    def test_collaborators_and_cover_are_refused_on_a_story(self, client_with_token, social_account):
        for extra in ({"collaborators": ["_brandone"]}, {"cover_timestamp_ms": 0}):
            assert _post(client_with_token, self._story_body(social_account, **extra)).status_code == 422
        assert not Post.objects.exists()

    def test_options_are_refused_on_another_platform(self, client_with_token, social_account):
        for extra in ({"collaborators": ["_brandone"]}, {"mentions": [{"username": "_brandone"}]}):
            body = {"social_account_id": str(social_account.id), "caption": "Example", **extra}
            assert _post(client_with_token, body).status_code == 422
        assert not Post.objects.exists()

    def test_a_reel_cover_is_a_frame_or_an_image(self, client_with_token, social_account):
        from apps.media_library.models import MediaAsset

        body = self._story_body(social_account)
        image_id = body["media_asset_ids"][0]
        videos = [
            MediaAsset.objects.create(
                workspace=social_account.workspace,
                organization=social_account.workspace.organization,
                filename=f"reel-{i}.mp4",
                media_type="video",
                mime_type="video/mp4",
                duration=10,
                processing_status="completed",
            )
            for i in range(2)
        ]
        body.update(post_type="reel", media_asset_ids=[str(videos[0].id)])
        assert _post(client_with_token, {**body, "cover_timestamp_ms": 10_001}).status_code == 422
        both = {"cover_timestamp_ms": 1, "cover_media_id": image_id}
        assert _post(client_with_token, {**body, **both}).status_code == 422
        # The cover has to be an image of this workspace.
        assert _post(client_with_token, {**body, "cover_media_id": str(videos[1].id)}).status_code == 422

        created = _post(client_with_token, {**body, "cover_timestamp_ms": 1500}).json()
        assert created["platform_posts"][0]["cover_timestamp_ms"] == 1500

        def patched(payload):
            response = self._patch(client_with_token, created["id"], payload)
            assert response.status_code == 200, response.content
            child = response.json()["platform_posts"][0]
            return child["cover_timestamp_ms"], child["cover_media_id"]

        assert patched({"cover_media_id": image_id}) == (None, image_id)
        # Another video leaves no cover behind from the one it replaces.
        assert patched({"media_asset_ids": [str(videos[1].id)]}) == (None, None)

    def test_instagram_format_rejects_other_platform_before_creation(self, client_with_token, social_account):
        response = _post(
            client_with_token,
            {
                "social_account_id": str(social_account.id),
                "caption": "Example",
                "post_type": "story",
            },
        )
        assert response.status_code == 422
        assert not Post.objects.exists()

    def test_all_three_fields_persist_to_platform_specific_columns(self, client_with_token, social_account):
        r = _post(
            client_with_token,
            {
                "social_account_id": str(social_account.id),
                "caption": "default caption",
                "title": "default title",
                "first_comment": "default first comment",
                "platform_overrides": [
                    {
                        "social_account_id": str(social_account.id),
                        "title": "LinkedIn-specific title",
                        "caption": "LinkedIn-specific caption",
                        "first_comment": "LinkedIn-specific first comment",
                    }
                ],
                "action": "draft",
            },
        )
        assert r.status_code == 201, r.content
        post = Post.objects.get()
        pp = PlatformPost.objects.get(post=post)
        assert pp.platform_specific_title == "LinkedIn-specific title"
        assert pp.platform_specific_caption == "LinkedIn-specific caption"
        assert pp.platform_specific_first_comment == "LinkedIn-specific first comment"
        # effective_* falls through correctly.
        assert pp.effective_title == "LinkedIn-specific title"
        assert pp.effective_caption == "LinkedIn-specific caption"
        assert pp.effective_first_comment == "LinkedIn-specific first comment"

    def test_only_provided_fields_override(self, client_with_token, social_account):
        """An override entry that sets ``caption`` only must leave
        title and first_comment falling back to the post's defaults.
        """
        r = _post(
            client_with_token,
            {
                "social_account_id": str(social_account.id),
                "caption": "default caption",
                "title": "default title",
                "first_comment": "default first comment",
                "platform_overrides": [
                    {
                        "social_account_id": str(social_account.id),
                        "caption": "ONLY caption is platform-specific",
                    }
                ],
                "action": "draft",
            },
        )
        assert r.status_code == 201, r.content
        pp = PlatformPost.objects.get()
        assert pp.platform_specific_caption == "ONLY caption is platform-specific"
        assert pp.platform_specific_title is None
        assert pp.platform_specific_first_comment is None
        # effective_title / effective_first_comment fall back to post.
        assert pp.effective_title == "default title"
        assert pp.effective_first_comment == "default first comment"
        assert pp.effective_caption == "ONLY caption is platform-specific"

    def test_empty_string_override_is_explicit_blank(self, client_with_token, social_account):
        """Empty string is treated as an explicit override (to blank the
        value out for this platform only). ``None`` would be "no override".
        """
        r = _post(
            client_with_token,
            {
                "social_account_id": str(social_account.id),
                "caption": "default caption",
                "first_comment": "default first comment",
                "platform_overrides": [
                    {
                        "social_account_id": str(social_account.id),
                        "first_comment": "",
                    }
                ],
                "action": "draft",
            },
        )
        assert r.status_code == 201, r.content
        pp = PlatformPost.objects.get()
        assert pp.platform_specific_first_comment == ""
        assert pp.effective_first_comment == ""  # explicit blank, NOT the post's default

    def test_no_platform_overrides_field_keeps_defaults(self, client_with_token, social_account):
        """The existing behavior — no overrides — must still work."""
        r = _post(
            client_with_token,
            {
                "social_account_id": str(social_account.id),
                "caption": "just defaults",
                "action": "draft",
            },
        )
        assert r.status_code == 201
        pp = PlatformPost.objects.get()
        assert pp.platform_specific_title is None
        assert pp.platform_specific_caption is None
        assert pp.platform_specific_first_comment is None

    def test_override_for_unrelated_account_is_422(self, db, client_with_token, social_account, workspace):
        """The plan calls this out: silently no-op'd overrides are a
        footgun. An override social_account_id that isn't this post's
        target must be rejected before persistence.
        """
        from apps.social_accounts.models import SocialAccount

        other = SocialAccount.objects.create(
            workspace=workspace,
            platform="linkedin_personal",
            account_platform_id="li-other",
            account_name="Other",
            connection_status="connected",
        )
        r = _post(
            client_with_token,
            {
                "social_account_id": str(social_account.id),
                "caption": "default",
                "platform_overrides": [
                    {
                        "social_account_id": str(other.id),
                        "caption": "would be applied to wrong account",
                    }
                ],
                "action": "draft",
            },
        )
        assert r.status_code == 422, r.content
        assert "social_account_id" in r.json()["detail"]
        assert Post.objects.count() == 0
