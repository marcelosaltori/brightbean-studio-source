"""Meta's deauthorize and data deletion callbacks for Instagram Login.

The deletion is irreversible and its endpoint is public, so most of these pin
down which requests must leave every account untouched.
"""

import base64
import hashlib
import hmac
import json
from unittest.mock import patch

import pytest
from background_task.models import Task
from django.utils import timezone

from apps.composer.models import PlatformPost, Post
from apps.credentials.models import PlatformCredential
from apps.inbox.models import InboxMessage
from apps.notifications.models import Notification
from apps.organizations.models import Organization
from apps.social_accounts.meta_privacy import delete_requested_data
from apps.social_accounts.models import DataDeletionRequest, SocialAccount
from apps.social_accounts.services import app_scoped_id
from apps.workspaces.models import Workspace
from providers.types import AccountProfile

pytestmark = pytest.mark.django_db

SECRET = "ig-app-secret"
DEAUTHORIZE = "/webhooks/instagram_login/deauthorize/"
DELETION = "/webhooks/instagram_login/data-deletion/"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _signed(secret=SECRET, **payload):
    body = _b64(json.dumps({"algorithm": "HMAC-SHA256", "issued_at": 1, "user_id": "29520001", **payload}).encode())
    return f"{_b64(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())}.{body}"


def _connect(workspace, *, scoped="29520001", native="17841001", platform="instagram_login"):
    return SocialAccount.objects.create(
        workspace=workspace,
        platform=platform,
        account_platform_id=native,
        app_scoped_id=scoped,
        account_name="Shop",
        oauth_access_token="tok",
        oauth_refresh_token="ref",
    )


def _workspace(secret, platform="instagram_login"):
    org = Organization.objects.create(name="Org")
    PlatformCredential.objects.create(
        organization=org, platform=platform, credentials={"client_id": "1", "client_secret": secret}
    )
    return Workspace.objects.create(organization=org, name="WS")


@pytest.fixture
def workspace(db):
    return _workspace(SECRET)


@pytest.fixture
def account(workspace):
    return _connect(workspace)


def _message(account, **kwargs):
    return InboxMessage.objects.create(
        workspace=account.workspace,
        social_account=account,
        platform_message_id=kwargs.pop("pid", "m1"),
        message_type="dm",
        sender_name="Ada",
        body="private",
        received_at=timezone.now(),
    )


def _run_pending():
    for pk in DataDeletionRequest.objects.filter(completed_at=None).values_list("pk", flat=True):
        delete_requested_data(pk)


def test_deauthorize_disconnects_but_keeps_the_data(client, account):
    _message(account)
    assert client.post(DEAUTHORIZE, {"signed_request": _signed()}).status_code == 200

    account.refresh_from_db()
    assert account.connection_status == "disconnected"
    assert (account.oauth_access_token, account.oauth_refresh_token) == ("", "")
    assert account.inbox_messages.count() == 1


def test_deletion_removes_the_account_and_everything_under_it(client, user, account, workspace):
    other = _connect(workspace, scoped="29529999", native="17849999")
    kept_message = _message(other, pid="m2")
    message = _message(account)
    for target in (message, kept_message):
        Notification.objects.create(
            user=user, event_type="new_inbox_message", title="t", body="private", data={"message_id": str(target.pk)}
        )
    only_here, shared = (Post.objects.create(workspace=workspace, author=user, caption=c) for c in "ab")
    PlatformPost.objects.create(post=only_here, social_account=account)
    PlatformPost.objects.create(post=shared, social_account=account)
    PlatformPost.objects.create(post=shared, social_account=other)

    response = client.post(DELETION, {"signed_request": _signed()}).json()
    account.refresh_from_db()
    assert account.connection_status == "disconnected"
    assert Task.objects.filter(task_name__endswith="run_data_deletion").count() == 1
    assert "Deletion in progress" in client.get(response["url"]).content.decode()

    _run_pending()

    assert list(SocialAccount.objects.all()) == [other]
    assert list(InboxMessage.objects.all()) == [kept_message]
    assert [n.data["message_id"] for n in Notification.objects.all()] == [str(kept_message.pk)]
    assert list(Post.objects.all()) == [shared]
    request = DataDeletionRequest.objects.get(confirmation_code=response["confirmation_code"])
    assert (request.accounts_deleted, request.account_ids) == (1, [])
    assert response["confirmation_code"].isalnum()
    assert "Your data was deleted" in client.get(response["url"]).content.decode()


def test_deletion_reaches_every_workspace_of_the_same_person(client, account, workspace):
    second = Workspace.objects.create(organization=workspace.organization, name="Agency")
    _connect(second)
    client.post(DELETION, {"signed_request": _signed()})
    _run_pending()
    assert not SocialAccount.objects.exists()


def test_the_native_id_is_also_recognised(client, workspace):
    _connect(workspace, scoped="")
    client.post(DELETION, {"signed_request": _signed(user_id="17841001")})
    _run_pending()
    assert not SocialAccount.objects.exists()


def test_the_parent_meta_app_may_sign(client, account, workspace):
    PlatformCredential.objects.create(
        organization=workspace.organization,
        platform="facebook",
        credentials={"client_id": "2", "client_secret": "meta-app-secret"},
    )
    client.post(DEAUTHORIZE, {"signed_request": _signed("meta-app-secret")})
    account.refresh_from_db()
    assert account.connection_status == "disconnected"


def _tampered():
    signature, _ = _signed().split(".")
    return f"{signature}.{_signed(user_id='29529999').split('.')[1]}"


@pytest.mark.parametrize("path", [DEAUTHORIZE, DELETION])
@pytest.mark.parametrize(
    "raw",
    ["", ".", "abc", "é.é", "a.b.c", _signed("wrong"), _signed(""), _tampered(), _signed(algorithm="none")],
)
def test_a_request_not_signed_by_the_app_changes_nothing(client, account, path, raw):
    assert client.post(path, {"signed_request": raw}).status_code == 403
    account.refresh_from_db()
    assert account.connection_status == "connected"
    assert not DataDeletionRequest.objects.exists()


def test_another_organizations_secret_cannot_touch_the_account(client, account):
    _workspace("other-secret")
    client.post(DELETION, {"signed_request": _signed("other-secret")})
    _run_pending()
    account.refresh_from_db()
    assert account.connection_status == "connected"


@pytest.mark.parametrize("user_id", ["", None, "404"])
def test_an_unknown_person_gets_an_honest_answer(client, workspace, user_id):
    kept = _connect(workspace, scoped="")
    response = client.post(DELETION, {"signed_request": _signed(user_id=user_id)}).json()
    assert "No data found" in client.get(response["url"]).content.decode()
    kept.refresh_from_db()
    assert kept.connection_status == "connected"


def test_accounts_of_other_platforms_are_never_matched(client, workspace):
    kept = _connect(workspace, platform="facebook")
    client.post(DELETION, {"signed_request": _signed()})
    _run_pending()
    assert SocialAccount.objects.filter(pk=kept.pk, connection_status="connected").exists()


def test_a_failed_deletion_stays_open_and_can_run_again(client, account):
    client.post(DELETION, {"signed_request": _signed()})
    with patch("apps.social_accounts.services.delete_account", side_effect=RuntimeError), pytest.raises(RuntimeError):
        _run_pending()
    assert DataDeletionRequest.objects.get().completed_at is None
    _run_pending()
    assert DataDeletionRequest.objects.get().accounts_deleted == 1


def test_get_is_refused_and_unknown_codes_are_not_found(client):
    assert client.get(DEAUTHORIZE).status_code == 405
    assert client.get(DELETION).status_code == 405
    assert client.get(f"{DELETION}nope/").status_code == 404


def test_the_scoped_id_is_only_kept_for_instagram_login():
    profile = AccountProfile(platform_id="17841001", name="Shop", extra={"id": "29520001", "user_id": "17841001"})
    assert app_scoped_id("instagram_login", profile) == "29520001"
    assert app_scoped_id("facebook", profile) == ""


def test_health_check_learns_the_scoped_id_of_existing_accounts(workspace):
    from apps.social_accounts.tasks import _check_social_account_health

    account = _connect(workspace, scoped="")
    profile = AccountProfile(platform_id="17841001", name="Shop", extra={"id": "29520001"})
    with patch("providers.get_provider") as get_provider:
        get_provider.return_value.get_profile.return_value = profile
        _check_social_account_health(str(account.pk))
    account.refresh_from_db()
    assert account.app_scoped_id == "29520001"
